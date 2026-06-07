import os
import sys
import glob
import io
import csv
import re
import json
import hashlib
import logging
import time
import sqlite3
from datetime import datetime
from pathlib import Path

import pytesseract
from PIL import Image
import fitz

pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"

BASE_DIR = Path(__file__).parent
ENTRADA_DIR = BASE_DIR / "entrada"
TEXTO_DIR = BASE_DIR / "texto"
DATOS_DIR = BASE_DIR / "datos"
CONFIG_DIR = BASE_DIR / "config"

for d in [ENTRADA_DIR, TEXTO_DIR, DATOS_DIR, CONFIG_DIR]:
    d.mkdir(exist_ok=True)

STATE_FILE = DATOS_DIR / "processed_files.json"
CSV_FILE = DATOS_DIR / "resultados.csv"
DB_FILE = DATOS_DIR / "resultados.db"
LOG_FILE = DATOS_DIR / "ocr_log.txt"
GIT_CONFIG_FILE = CONFIG_DIR / "git_config.json"

SUPPORTED_IMG = ("*.jpg", "*.jpeg", "*.png", "*.bmp", "*.tiff", "*.tif")
SUPPORTED_PDF = ("*.pdf",)

COLUMNS = [
    "ARCHIVO", "FACTURA_NUM", "FECHA", "ID_CLIENTE", "TERMINOS",
    "DESCRIPCION", "CANT", "PRECIO_UNITARIO", "MONTO", "TOTAL",
]

AMOUNT_RE = re.compile(r"[({]?\d{1,3}(?:\.\d{3})*[,.]\d{2}[)}]?")
DATE_RE = re.compile(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})")
FACTURA_NUM_RE = re.compile(r"(\d{3,6})\s+\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}")
CLIENT_ID_RE = re.compile(r"(\d{2,6})\s+(Pagadero|Neto|Contado|Cr\xe9dito|Efectivo|Transferencia|Inmediato)")
TOTAL_RE = re.compile(r"(?:TOTAL|SUBTOTAL|IMPORTE)\s*[:.]?\s*[({\[]?(\d{1,3}(?:[.\s]\d{3})*[,.]\d{2})[)}\]]?", re.IGNORECASE)

OCR_GARBLE = {"el": "1", "l": "1", "I": "1", "O": "0", "S": "5", "B": "8"}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger("ocr")


def file_hash(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {"processed": {}}
    return {"processed": {}}


def save_state(state: dict):
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def init_db():
    conn = sqlite3.connect(str(DB_FILE))
    cur = conn.cursor()
    cols = ", ".join(f'"{c}" TEXT' for c in COLUMNS)
    cur.execute(
        f'CREATE TABLE IF NOT EXISTS facturas ('
        f'  id INTEGER PRIMARY KEY AUTOINCREMENT, '
        f'  {cols}, '
        f'  procesado_en TEXT NOT NULL'
        f')'
    )
    conn.commit()
    conn.close()


def append_db(rows: list[dict]):
    conn = sqlite3.connect(str(DB_FILE))
    cur = conn.cursor()
    placeholders = ", ".join("?" for _ in COLUMNS)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    data = []
    for r in rows:
        data.append(tuple(r.get(c, "") for c in COLUMNS) + (now,))
    cur.executemany(
        f'INSERT INTO facturas ({", ".join(COLUMNS)}, procesado_en) VALUES ({placeholders}, ?)',
        data,
    )
    conn.commit()
    conn.close()


def export_csv():
    conn = sqlite3.connect(str(DB_FILE))
    cur = conn.cursor()
    cur.execute(f'SELECT {", ".join(COLUMNS)} FROM facturas ORDER BY id')
    rows = cur.fetchall()
    conn.close()
    with open(CSV_FILE, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(COLUMNS)
        writer.writerows(rows)
    log.info(f"CSV regenerado: {CSV_FILE.name} ({len(rows)} filas)")


def query_db(sql: str):
    conn = sqlite3.connect(str(DB_FILE))
    cur = conn.cursor()
    try:
        cur.execute(sql)
        rows = cur.fetchall()
        col_names = [d[0] for d in cur.description] if cur.description else []
        if col_names:
            print(" | ".join(col_names))
            print("-" * (sum(len(c) for c in col_names) + 3 * len(col_names)))
            for r in rows:
                print(" | ".join(str(v) if v is not None else "" for v in r))
        print(f"\n({len(rows)} filas)")
    except Exception as e:
        log.error(f"Error en query: {e}")
    conn.close()


def load_git_config() -> dict:
    if GIT_CONFIG_FILE.exists():
        try:
            return json.loads(GIT_CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_git_config(cfg: dict):
    GIT_CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def setup_git():
    print("=" * 60)
    print("  CONFIGURACION DE GIT + GITHUB")
    print("=" * 60)
    print()

    import subprocess

    repo_name = input("Nombre del repositorio en GitHub (ej: facturas-ocr): ").strip()
    if not repo_name:
        print("Nombre invalido.")
        return

    visibility = input("Repositorio privado? (s/n): ").strip().lower()
    private = "--private" if visibility == "s" else "--public"

    if not (BASE_DIR / ".git").exists():
        log.info("Inicializando repositorio git...")
        subprocess.run(["git", "init"], cwd=str(BASE_DIR), capture_output=True)

    gitignore_path = BASE_DIR / ".gitignore"
    if not gitignore_path.exists():
        gitignore_path.write_text(
            "*.txt\n"
            "ocr_log.txt\n"
            "__pycache__/\n"
            "*.pyc\n"
            ".DS_Store\n"
            "processed_files.json\n",
            encoding="utf-8",
        )
        log.info(".gitignore creado.")

    result = subprocess.run(["gh", "auth", "status"], capture_output=True, text=True)
    if result.returncode != 0:
        print()
        print("No has iniciado sesion en GitHub CLI.")
        print("Ejecuta este comando en otra terminal y vuelve a ejecutar --setup-git:")
        print()
        print("  gh auth login")
        print()
        return

    subprocess.run(
        ["git", "add", ".gitignore"],
        cwd=str(BASE_DIR),
        capture_output=True,
    )
    subprocess.run(
        ["git", "commit", "-m", "OCR: configuracion inicial"],
        cwd=str(BASE_DIR),
        capture_output=True,
    )

    log.info(f"Creando repositorio '{repo_name}' en GitHub...")
    result = subprocess.run(
        ["gh", "repo", "create", repo_name, private, "--source=.", "--remote=origin", "--push"],
        cwd=str(BASE_DIR),
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        log.error(f"Error creando repositorio: {result.stderr}")
        log.info("Puedes crearlo manualmente en https://github.com/new y luego ejecutar:")
        log.info(f'  git remote add origin https://github.com/TU_USUARIO/{repo_name}.git')
        log.info(f'  git push -u origin HEAD')
        return

    remote_url = result.stdout.strip()
    m = re.search(r"https?://[^\s]+", result.stdout or "")
    if m:
        remote_url = m.group()

    log.info(f"Repositorio creado: {remote_url}")

    cfg = {
        "repo_name": repo_name,
        "remote_url": remote_url,
        "enabled": True,
    }
    save_git_config(cfg)

    if CSV_FILE.exists() or DB_FILE.exists():
        subprocess.run(
            ["git", "add", str(CSV_FILE.relative_to(BASE_DIR)), str(DB_FILE.relative_to(BASE_DIR))],
            cwd=str(BASE_DIR),
            capture_output=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "OCR: datos iniciales"],
            cwd=str(BASE_DIR),
            capture_output=True,
        )
        subprocess.run(["git", "push"], cwd=str(BASE_DIR), capture_output=True)

    print()
    print("=" * 60)
    print("  GIT CONFIGURADO CORRECTAMENTE")
    print(f"  Repositorio: {remote_url}")
    print("  Usa --git-auto para subir automaticamente.")
    print("=" * 60)


def git_commit_push(fnames: list[str], rows_count: int):
    import subprocess

    cfg = load_git_config()
    if not cfg.get("enabled"):
        return
    if not (BASE_DIR / ".git").exists():
        return

    msg = f"OCR: {', '.join(fnames)} ({rows_count} filas)"
    try:
        subprocess.run(
            ["git", "add", str(CSV_FILE.relative_to(BASE_DIR)), str(DB_FILE.relative_to(BASE_DIR))],
            cwd=str(BASE_DIR),
            capture_output=True,
            check=True,
        )
        result = subprocess.run(
            ["git", "diff", "--cached", "--quiet"],
            cwd=str(BASE_DIR),
            capture_output=True,
        )
        if result.returncode == 0:
            return
        subprocess.run(
            ["git", "commit", "-m", msg],
            cwd=str(BASE_DIR),
            capture_output=True,
            check=True,
        )
        subprocess.run(
            ["git", "push"],
            cwd=str(BASE_DIR),
            capture_output=True,
            check=True,
        )
        log.info(f"  -> Subido a GitHub")
    except Exception as e:
        log.warning(f"  -> Error en git push: {e}")


def preprocess_image(img: Image.Image) -> Image.Image:
    import cv2
    import numpy as np

    arr = cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2BGR)
    gray = cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY)
    thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]

    horiz = cv2.morphologyEx(thresh, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (60, 1)), iterations=2)
    vert = cv2.morphologyEx(thresh, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 60)), iterations=2)
    lines = cv2.add(horiz, vert)

    result = cv2.subtract(thresh, lines)
    result = cv2.bitwise_not(result)
    result = cv2.medianBlur(result, 1)

    return Image.fromarray(result)


def ocr_image(img_path: str) -> str:
    img = Image.open(img_path)
    img = preprocess_image(img)
    text = pytesseract.image_to_string(img, lang="spa+eng", config="--psm 6")
    return text


def ocr_pdf(pdf_path: str) -> str:
    doc = fitz.open(pdf_path)
    full_text_parts = []
    for page_num in range(len(doc)):
        page = doc.load_page(page_num)
        pix = page.get_pixmap(dpi=600)
        img_bytes = pix.tobytes("png")
        img = Image.open(io.BytesIO(img_bytes))
        img = preprocess_image(img)
        text = pytesseract.image_to_string(img, lang="spa+eng", config="--psm 6")
        full_text_parts.append(f"--- Page {page_num + 1} ---\n{text}")
    doc.close()
    return "\n\n".join(full_text_parts)


def clean_line(line: str) -> str:
    noise_chars = set("|_=-~^'\"\u2022\u2014\u2013")
    cleaned = "".join(c for c in line if c not in noise_chars)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def is_noise(line: str) -> bool:
    if len(line) < 5:
        return True
    special = sum(1 for c in line if c in "|_=-~^'\"\u2022\u2014\u2013")
    alpha = sum(1 for c in line if c.isalpha())
    if alpha == 0 and len(line) > 3:
        return True
    return special > len(line) * 0.4


def parse_amount(s: str) -> str:
    s = s.strip().replace(" ", "").replace(".", "").replace(",", ".")
    m = re.search(r"[({]?(\d+(?:\.\d{1,2})?)[)}]?", s)
    if m:
        val = m.group(1)
        if ("(" in s and ")" in s) or ("{" in s and "}" in s):
            val = "-" + val
        return val
    return ""


def extract_header_info(lines: list[str]) -> dict:
    info: dict = {"FACTURA_NUM": "", "FECHA": "", "ID_CLIENTE": "", "TERMINOS": "", "TOTAL": ""}
    for i, line in enumerate(lines):
        cl = clean_line(line)

        if "FACTURA #" in cl.upper() or "FACTURA#" in cl.upper():
            for j in range(i + 1, min(i + 5, len(lines))):
                nxt = clean_line(lines[j])
                m = FACTURA_NUM_RE.search(nxt)
                if m:
                    info["FACTURA_NUM"] = m.group(1)
                    d = DATE_RE.search(nxt)
                    if d:
                        info["FECHA"] = f"{d.group(1)}/{d.group(2)}/{d.group(3)}"
                    break

        if "IDENTIFICACION" in cl.upper() or "ID DEL CLIENTE" in cl.upper() or "CLIENTE" in cl.upper():
            for j in range(i + 1, min(i + 5, len(lines))):
                nxt = clean_line(lines[j])
                m = CLIENT_ID_RE.search(nxt)
                if m:
                    info["ID_CLIENTE"] = m.group(1)
                    info["TERMINOS"] = m.group(2)
                    break

        m = TOTAL_RE.search(cl)
        if m:
            info["TOTAL"] = m.group(1).replace(" ", "").replace(".", "").replace(",", ".")
            if "(" in cl and ")" in cl:
                info["TOTAL"] = "-" + info["TOTAL"]

    if not info["FACTURA_NUM"]:
        for line in lines:
            m = FACTURA_NUM_RE.search(clean_line(line))
            if m:
                info["FACTURA_NUM"] = m.group(1)
                d = DATE_RE.search(clean_line(line))
                if d:
                    info["FECHA"] = f"{d.group(1)}/{d.group(2)}/{d.group(3)}"
                break

    if not info["ID_CLIENTE"]:
        for line in lines:
            m = CLIENT_ID_RE.search(clean_line(line))
            if m:
                info["ID_CLIENTE"] = m.group(1)
                info["TERMINOS"] = m.group(2)
                break

    return info


def extract_detail_rows(lines: list[str]) -> list[dict]:
    rows = []
    in_table = False
    for line in lines:
        cl = clean_line(line)
        if not cl or is_noise(cl):
            continue

        upper_line = cl.upper()
        upper_line = upper_line.replace("\xd3", "O").replace("\xcd", "I").replace("\xc9", "E").replace("V", "U").replace("\xd1", "N")
        is_header = (
            re.search(r"^DESCRIPCION", upper_line)
            or re.search(r"PRECIO.*MONTO", upper_line)
            or re.search(r"DESCRIPCION.*MONTO", upper_line)
            or re.search(r"DESCRIPCION.*CANT", upper_line)
            or re.search(r"CANT.*PRECIO.*MONTO", upper_line)
        )
        if is_header:
            in_table = True
            continue

        if in_table:
            if re.search(r"(?:SUBTOTAL|TOTAL|IMPORTE|IVA|SUMA)", cl.upper()):
                in_table = False
                continue

            amounts = AMOUNT_RE.findall(cl)
            if not amounts:
                continue

            desc = cl
            for a in amounts:
                desc = desc.replace(a, "", 1)
            desc = re.sub(r"\s+", " ", desc).strip()
            desc = re.sub(r"^\d+\s+", "", desc).strip()
            desc = re.sub(r"\s*\|\s*", "", desc).strip()

            if not desc:
                continue
            if len(desc) < 2 or len(desc) > 200:
                continue

            row = {"DESCRIPCION": desc, "CANT": "", "PRECIO_UNITARIO": "", "MONTO": ""}

            raw = cl
            for a in amounts:
                raw = raw.replace(a, "", 1)
            raw = re.sub(r"\s+", " ", raw).strip()
            tokens_before_amounts = raw.split()

            if len(amounts) == 1:
                row["MONTO"] = parse_amount(amounts[0])
                if tokens_before_amounts:
                    last = tokens_before_amounts[-1].strip(",. ")
                    row["CANT"] = OCR_GARBLE.get(last, last)
            elif len(amounts) == 2:
                row["PRECIO_UNITARIO"] = parse_amount(amounts[0])
                row["MONTO"] = parse_amount(amounts[1])
                if tokens_before_amounts:
                    last = tokens_before_amounts[-1].strip(",. ")
                    cand = OCR_GARBLE.get(last, last)
                    if cand.isdigit() and cand != row["PRECIO_UNITARIO"]:
                        row["CANT"] = cand
            elif len(amounts) >= 3:
                row["CANT"] = amounts[0]
                row["PRECIO_UNITARIO"] = parse_amount(amounts[1])
                row["MONTO"] = parse_amount(amounts[2])

            if not row["CANT"]:
                qty_m = re.search(r"(\d+)\s*(?:hora|unidad|pza|pieza|und|hr|art|servicio|unid|d\xeda|dia|mes)", desc, re.IGNORECASE)
                if qty_m:
                    row["CANT"] = qty_m.group(1)

            is_discount = "descuento" in desc.lower() or desc.lower().startswith("descuent")

            if not row["CANT"] and row["PRECIO_UNITARIO"] and row["MONTO"] and row["PRECIO_UNITARIO"] == row["MONTO"] and not is_discount:
                row["CANT"] = "1"

            desc = re.sub(r"\s+\d+$", "", desc).strip()
            row["DESCRIPCION"] = desc

            rows.append(row)

    return rows


def parse_factura(text: str) -> tuple[dict, list[dict]]:
    lines = text.splitlines()
    clean_lines = []
    for line in lines:
        cleaned = clean_line(line)
        if cleaned:
            clean_lines.append(cleaned)
    header_info = extract_header_info(clean_lines)
    detail_rows = extract_detail_rows(clean_lines)
    return header_info, detail_rows


def process_file(file_path: str) -> list[dict]:
    fpath = Path(file_path)
    ext = fpath.suffix.lower()

    if ext in (".pdf",):
        text = ocr_pdf(str(fpath))
    else:
        text = ocr_image(str(fpath))

    txt_path = TEXTO_DIR / f"{fpath.stem}.txt"
    txt_path.write_text(text, encoding="utf-8")

    header, details = parse_factura(text)

    if not details:
        details = [{"DESCRIPCION": "", "CANT": "", "PRECIO_UNITARIO": "", "MONTO": ""}]

    csv_rows = []
    for d in details:
        csv_rows.append({
            "ARCHIVO": fpath.name,
            "FACTURA_NUM": header.get("FACTURA_NUM", ""),
            "FECHA": header.get("FECHA", ""),
            "ID_CLIENTE": header.get("ID_CLIENTE", ""),
            "TERMINOS": header.get("TERMINOS", ""),
            "DESCRIPCION": d.get("DESCRIPCION", ""),
            "CANT": d.get("CANT", ""),
            "PRECIO_UNITARIO": d.get("PRECIO_UNITARIO", ""),
            "MONTO": d.get("MONTO", ""),
            "TOTAL": header.get("TOTAL", ""),
        })

    return csv_rows


def append_csv(rows: list[dict]):
    try:
        file_exists = CSV_FILE.exists()
        with open(CSV_FILE, "a", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=COLUMNS)
            if not file_exists:
                writer.writeheader()
            writer.writerows(rows)
    except PermissionError:
        log.warning("CSV bloqueado en otro programa. Los datos estan seguros en SQLite.")


def get_pending_files(state: dict) -> list[str]:
    files_found = []
    for pattern in SUPPORTED_IMG + SUPPORTED_PDF:
        files_found.extend(glob.glob(str(ENTRADA_DIR / pattern)))

    pending = []
    for file_path in sorted(files_found):
        fpath = Path(file_path)
        fname = fpath.name
        h = file_hash(file_path)
        entry = state["processed"].get(fname)
        if entry is None:
            pending.append(file_path)
        elif entry.get("hash") != h:
            log.info(f"  Hash cambiado, reprocesando: {fname}")
            pending.append(file_path)
        else:
            log.debug(f"  Ya procesado: {fname}")

    return pending


def get_all_files() -> list[str]:
    files = []
    for pattern in SUPPORTED_IMG + SUPPORTED_PDF:
        files.extend(glob.glob(str(ENTRADA_DIR / pattern)))
    return sorted(files)


def process_all(state: dict, git_auto: bool = False) -> int:
    init_db()
    pending = get_pending_files(state)

    if not pending:
        conn = sqlite3.connect(str(DB_FILE))
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM facturas")
        db_count = cur.fetchone()[0]
        conn.close()
        if db_count == 0 and state.get("processed"):
            log.info("DB vacia pero hay archivos en estado. Reprocesando todo...")
            pending = get_all_files()
        if not pending:
            log.info("No hay archivos nuevos por procesar.")
            return 0
    total_rows = 0
    processed_names = []
    for file_path in pending:
        fname = Path(file_path).name
        log.info(f"Procesando: {fname}")
        try:
            rows = process_file(file_path)
            append_csv(rows)
            append_db(rows)
            state["processed"][fname] = {
                "hash": file_hash(file_path),
                "timestamp": datetime.now().isoformat(),
                "status": "ok",
                "rows": len(rows),
            }
            total_rows += len(rows)
            processed_names.append(fname)
            log.info(f"  -> {len(rows)} l\xednea(s) extra\xedda(s)")
        except Exception as e:
            log.error(f"  ERROR: {e}")
            state["processed"][fname] = {
                "hash": file_hash(file_path),
                "timestamp": datetime.now().isoformat(),
                "status": "error",
                "error": str(e),
            }

    save_state(state)
    log.info(f"Total: {len(pending)} archivo(s), {total_rows} fila(s)")

    if git_auto and processed_names:
        git_commit_push(processed_names, total_rows)

    return total_rows


def watch_loop(interval: int = 10, git_auto: bool = False):
    log.info(f"Modo vigilancia activado (revisando cada {interval}s)")
    log.info(f"Directorio: {BASE_DIR}")
    log.info("Presiona Ctrl+C para detener.")
    init_db()
    state = load_state()
    while True:
        try:
            count = process_all(state, git_auto=git_auto)
            if count > 0:
                log.info(f"CSV + SQLite actualizados")
        except Exception as e:
            log.error(f"Error en ciclo de vigilancia: {e}")
        time.sleep(interval)


def main():
    import argparse

    parser = argparse.ArgumentParser(
        description="OCR local de facturas - procesamiento masivo automatico"
    )
    parser.add_argument("--watch", "-w", action="store_true", help="Modo vigilancia: monitorea nuevos archivos cada N segundos")
    parser.add_argument("--interval", "-i", type=int, default=10, help="Intervalo de revision en segundos (default: 10)")
    parser.add_argument("--force", "-f", action="store_true", help="Forzar reprocesamiento de todos los archivos")
    parser.add_argument("--reset", action="store_true", help="Reiniciar estado, DB y CSV")
    parser.add_argument("--status", "-s", action="store_true", help="Mostrar estado actual")
    parser.add_argument("--export-csv", action="store_true", help="Regenerar resultados.csv desde SQLite")
    parser.add_argument("--query", "-q", type=str, help="Ejecutar consulta SQL en resultados.db")
    parser.add_argument("--setup-git", action="store_true", help="Configurar repositorio Git + GitHub para auto-subida")
    parser.add_argument("--git-auto", action="store_true", help="Subir automaticamente a GitHub tras procesar")

    args = parser.parse_args()

    if args.reset:
        for f in [STATE_FILE, CSV_FILE, DB_FILE]:
            if f.exists():
                f.unlink()
        log.info("Estado, DB y CSV reiniciados.")
        return

    if args.status:
        state = load_state()
        processed = state.get("processed", {})
        ok_count = sum(1 for v in processed.values() if v.get("status") == "ok")
        err_count = sum(1 for v in processed.values() if v.get("status") == "error")
        pending = get_pending_files(state)
        if DB_FILE.exists():
            conn = sqlite3.connect(str(DB_FILE))
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM facturas")
            db_rows = cur.fetchone()[0]
            conn.close()
        else:
            db_rows = 0
        log.info(f"Procesados OK: {ok_count}")
        log.info(f"Con error: {err_count}")
        log.info(f"Pendientes: {len(pending)}")
        log.info(f"Filas en DB: {db_rows}")
        return

    if args.export_csv:
        if not DB_FILE.exists():
            log.error("No hay base de datos para exportar.")
            return
        export_csv()
        return

    if args.query:
        if not DB_FILE.exists():
            log.error("No hay base de datos. Procesa archivos primero.")
            return
        query_db(args.query)
        return

    if args.setup_git:
        setup_git()
        return

    git_auto = args.git_auto
    if git_auto and not load_git_config().get("enabled"):
        log.error("Git no configurado. Ejecuta primero: python ocr_local.py --setup-git")
        return

    state = load_state()

    if args.force:
        for f in [CSV_FILE, DB_FILE]:
            if f.exists():
                f.unlink()
        state = {"processed": {}}
        log.info("Forzando reprocesamiento de todos los archivos...")

    if args.watch:
        watch_loop(args.interval, git_auto=git_auto)
    else:
        process_all(state, git_auto=git_auto)


if __name__ == "__main__":
    main()
