# -*- coding: utf-8 -*-
# app_streamlit_duplicador.py
# Streamlit GUI para duplicar PDFs, cambiar "EVOLUCIÓN PSICOLOGÍA" -> (PROMOCION Y PREVENCION) y (TAMIZAJE),
# guardando en otra carpeta con la MISMA estructura de subcarpetas.
#
# Requisitos:
#   pip install streamlit pymupdf
#
# Ejecutar:
#   streamlit run app_streamlit_duplicador.py

from __future__ import annotations

import os
import re
import csv
import time
import shutil
import unicodedata
import traceback
from io import StringIO

import streamlit as st
import fitz  # PyMuPDF


# -----------------------------
# Config
# -----------------------------
TARGET_VARIANTS = [
    "EVOLUCIÓN PSICOLOGÍA",
    "EVOLUCION PSICOLOGIA",
    "EVOLUCION PSICOLOGÍA",
    "EVOLUCIÓN PSICOLOGIA",
]

LABELS = [
    ("PROMOCION Y PREVENCION", "PROMOCION_Y_PREVENCION"),
    ("TAMIZAJE", "TAMIZAJE"),
]


# -----------------------------
# Helpers (sin pathlib)
# -----------------------------
def norm_word(s: str) -> str:
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = s.upper().strip()
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"^[^A-Z0-9]+|[^A-Z0-9]+$", "", s)
    return s


def win_long_path(p: str) -> str:
    if os.name == "nt":
        if p.startswith("\\\\?\\"):
            return p
        if len(p) >= 240:
            return "\\\\?\\" + p
    return p


def should_skip_generated(pdf_path: str) -> bool:
    u = os.path.basename(pdf_path).upper()
    return ("_PROMOCION_Y_PREVENCION" in u) or ("_TAMIZAJE" in u)


def iter_pdfs(root: str) -> list[str]:
    if os.path.isfile(root) and root.lower().endswith(".pdf"):
        return [root]
    if not os.path.isdir(root):
        return []
    pdfs = []
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            if fn.lower().endswith(".pdf"):
                pdfs.append(os.path.join(dirpath, fn))
    return pdfs


def find_base_style(page: fitz.Page) -> tuple[str, float]:
    try:
        td = page.get_text("dict")
        for b in td.get("blocks", []):
            if b.get("type") != 0:
                continue
            for line in b.get("lines", []):
                for span in line.get("spans", []):
                    t = norm_word(span.get("text", ""))
                    if "EVOLUCION" in t or "PSICOLOG" in t:
                        return span.get("font", "Helvetica-Bold"), float(span.get("size", 11.0))
    except Exception:
        pass
    return "Helvetica-Bold", 11.0


def insert_centered(page: fitz.Page, rect: fitz.Rect, text: str, base_font: str, base_size: float) -> None:
    for font in (base_font, "Helvetica-Bold", "helv"):
        try:
            tw = fitz.get_text_length(text, fontname=font, fontsize=base_size)
        except Exception:
            continue
        fs = base_size
        if tw > rect.width:
            fs = max(5.0, base_size * rect.width / tw * 0.98)
            tw = fitz.get_text_length(text, fontname=font, fontsize=fs)
        x = rect.x0 + (rect.width - tw) / 2
        y = rect.y0 + rect.height * 0.78
        try:
            page.insert_text((x, y), text, fontname=font, fontsize=fs, color=(0, 0, 0))
            return
        except Exception:
            continue

    page.insert_text((rect.x0, rect.y1 - 2), text, fontname="helv", fontsize=base_size, color=(0, 0, 0))


def find_title_rects(page: fitz.Page) -> list[fitz.Rect]:
    # 1) exacto
    rects = []
    for tv in TARGET_VARIANTS:
        rects.extend(page.search_for(tv))
    if rects:
        return rects

    # 2) tolerante: EVOLUCION* cerca de PSICOLOG*
    words = page.get_text("words")  # x0,y0,x1,y1,word,block,line,word_no
    if not words:
        return []
    words.sort(key=lambda w: (w[5], w[6], w[7]))

    found = []
    max_lookahead = 12
    for i, w in enumerate(words):
        if not norm_word(w[4]).startswith("EVOLUCION"):
            continue
        for j in range(i + 1, min(i + 1 + max_lookahead, len(words))):
            if norm_word(words[j][4]).startswith("PSICOLOG"):
                r1 = fitz.Rect(w[0], w[1], w[2], w[3])
                w2 = words[j]
                r2 = fitz.Rect(w2[0], w2[1], w2[2], w2[3])
                ru = r1 | r2
                ru = fitz.Rect(ru.x0 - 4, ru.y0 - 3, ru.x1 + 4, ru.y1 + 3)
                found.append(ru)
                break

    found.sort(key=lambda r: (round(r.y0, 1), round(r.x0, 1)))
    merged = []
    for r in found:
        if not merged:
            merged.append(r)
        else:
            last = merged[-1]
            if last.intersects(r) or abs(last.y0 - r.y0) < 6:
                merged[-1] = last | r
            else:
                merged.append(r)
    return merged


def make_variant(in_pdf: str, out_pdf: str, new_title: str,
                 force_rect: fitz.Rect | None = None, force_page: int = 0) -> tuple[bool, str]:
    doc = fitz.open(win_long_path(in_pdf))
    changed = False
    used_force = False

    for page in doc:
        rects = find_title_rects(page)
        if not rects:
            continue
        font, size = find_base_style(page)
        for r in rects:
            page.add_redact_annot(r, fill=(1, 1, 1))
        page.apply_redactions()
        for r in rects:
            insert_centered(page, r, new_title, font, size)
        changed = True

    if (not changed) and (force_rect is not None) and (0 <= force_page < doc.page_count):
        page = doc[force_page]
        font, size = find_base_style(page)
        page.add_redact_annot(force_rect, fill=(1, 1, 1))
        page.apply_redactions()
        insert_centered(page, force_rect, new_title, font, size)
        changed = True
        used_force = True

    if not changed:
        doc.close()
        return False, "NO_MATCH"

    os.makedirs(os.path.dirname(out_pdf), exist_ok=True)
    if os.path.exists(out_pdf):
        os.remove(out_pdf)

    doc.save(win_long_path(out_pdf))
    doc.close()
    return True, ("OK_FORCE" if used_force else "OK")


def process_all(src_root: str, dst_root: str,
                dry_run: bool, overwrite: bool, copy_original: bool,
                force_rect_vals: list[float] | None, force_page: int,
                progress_cb=None) -> tuple[dict, list[dict], str]:
    """
    Returns: (summary, log_rows, log_csv_text)
    """
    pdfs_all = iter_pdfs(src_root)
    pdfs = [p for p in pdfs_all if not should_skip_generated(p)]

    summary = {
        "pdfs_encontrados": len(pdfs),
        "copias_intentadas": 0,
        "ok": 0,
        "no_match": 0,
        "errores": 0,
        "skip": 0,
        "originales_copiados": 0,
    }

    log_rows: list[dict] = []

    force_rect = None
    if force_rect_vals and len(force_rect_vals) == 4:
        force_rect = fitz.Rect(*force_rect_vals)

    total_steps = max(1, len(pdfs) * 2)
    step = 0

    for pdf in sorted(pdfs):
        rel = os.path.relpath(pdf, src_root)
        rel_dir = os.path.dirname(rel)
        dst_dir = os.path.join(dst_root, rel_dir)
        os.makedirs(dst_dir, exist_ok=True)

        # copiar original opcional
        if copy_original:
            dst_original = os.path.join(dst_dir, os.path.basename(pdf))
            if (not os.path.exists(dst_original)) or overwrite:
                try:
                    if not dry_run:
                        if os.path.exists(dst_original):
                            os.remove(dst_original)
                        shutil.copy2(pdf, dst_original)
                    summary["originales_copiados"] += 1
                except Exception as e:
                    summary["errores"] += 1
                    log_rows.append({
                        "pdf_origen": pdf,
                        "rel_path": rel_dir,
                        "pdf_salida": dst_original,
                        "titulo_nuevo": "",
                        "status": "ERROR",
                        "detalle": f"copy_original: {e}"
                    })

        for title, suffix in LABELS:
            summary["copias_intentadas"] += 1
            stem = os.path.splitext(os.path.basename(pdf))[0]
            out_pdf = os.path.join(dst_dir, f"{stem}_{suffix}.pdf")

            if os.path.exists(out_pdf) and (not overwrite):
                summary["skip"] += 1
                log_rows.append({
                    "pdf_origen": pdf, "rel_path": rel_dir, "pdf_salida": out_pdf,
                    "titulo_nuevo": title, "status": "SKIP", "detalle": "Ya existe en destino"
                })
            else:
                try:
                    if dry_run:
                        log_rows.append({
                            "pdf_origen": pdf, "rel_path": rel_dir, "pdf_salida": out_pdf,
                            "titulo_nuevo": title, "status": "DRY_RUN", "detalle": "Simulación"
                        })
                    else:
                        changed, msg = make_variant(pdf, out_pdf, title, force_rect=force_rect, force_page=force_page)
                        if changed:
                            summary["ok"] += 1
                            log_rows.append({
                                "pdf_origen": pdf, "rel_path": rel_dir, "pdf_salida": out_pdf,
                                "titulo_nuevo": title, "status": "OK", "detalle": msg
                            })
                        else:
                            summary["no_match"] += 1
                            log_rows.append({
                                "pdf_origen": pdf, "rel_path": rel_dir, "pdf_salida": out_pdf,
                                "titulo_nuevo": title, "status": "NO_MATCH", "detalle": msg
                            })
                except Exception as e:
                    summary["errores"] += 1
                    tb = traceback.format_exc(limit=2)
                    log_rows.append({
                        "pdf_origen": pdf, "rel_path": rel_dir, "pdf_salida": out_pdf,
                        "titulo_nuevo": title, "status": "ERROR", "detalle": f"{e} | {tb}"
                    })

            step += 1
            if progress_cb:
                progress_cb(step / total_steps, pdf, title)

    # CSV para descargar
    sio = StringIO()
    w = csv.DictWriter(sio, fieldnames=["pdf_origen","rel_path","pdf_salida","titulo_nuevo","status","detalle"])
    w.writeheader()
    for r in log_rows:
        w.writerow(r)

    return summary, log_rows, sio.getvalue()


# -----------------------------
# Streamlit UI
# -----------------------------
st.set_page_config(page_title="Duplicador PYP", layout="wide")
st.title("Duplicar soportes PYP y renombrar título en PDF")

with st.sidebar:
    st.subheader("Rutas")
    src_root = st.text_input("ORIGEN (carpeta donde están los soportes)", value="")
    dst_root = st.text_input("DESTINO (carpeta donde se creará la estructura)", value="")

    st.caption("Tip: en local puedes copiar/pegar rutas de Windows tal cual. Ej: C:\\\\ruta\\\\carpeta")

    st.subheader("Opciones")
    dry_run = st.checkbox("Dry-run (no crear archivos)", value=False)
    overwrite = st.checkbox("Overwrite (sobrescribir si ya existe)", value=False)
    copy_original = st.checkbox("Copiar también el PDF original al destino", value=False)

    st.subheader("Fallback para PDFs escaneados (opcional)")
    use_force = st.checkbox("Usar force-rect", value=False)
    force_rect_vals = None
    force_page = 0
    if use_force:
        c1, c2 = st.columns(2)
        with c1:
            x0 = st.number_input("x0", value=230.0)
            y0 = st.number_input("y0", value=180.0)
        with c2:
            x1 = st.number_input("x1", value=410.0)
            y1 = st.number_input("y1", value=215.0)
        force_page = st.number_input("force-page (0-index)", min_value=0, value=0, step=1)
        force_rect_vals = [float(x0), float(y0), float(x1), float(y1)]

    run_btn = st.button("🚀 Ejecutar", type="primary")


def validate_paths(src: str, dst: str) -> tuple[bool, str]:
    if not src or not dst:
        return False, "Debes indicar ORIGEN y DESTINO."
    if not os.path.exists(src) or not os.path.isdir(src):
        return False, f"ORIGEN no existe o no es carpeta: {src}"
    try:
        os.makedirs(dst, exist_ok=True)
    except Exception as e:
        return False, f"No pude crear/usar DESTINO: {dst} | {e}"
    return True, ""


progress = st.progress(0)
status_box = st.empty()

if run_btn:
    ok, msg = validate_paths(src_root, dst_root)
    if not ok:
        st.error(msg)
    else:
        st.info("Procesando... (si hay PDFs abiertos en Adobe/Edge puede fallar el guardado)")
        t0 = time.time()

        def progress_cb(frac, pdf, title):
            progress.progress(min(1.0, max(0.0, frac)))
            status_box.write(f"**Procesando:** {os.path.basename(pdf)} → {title}")

        summary, log_rows, log_csv_text = process_all(
            src_root=src_root,
            dst_root=dst_root,
            dry_run=dry_run,
            overwrite=overwrite,
            copy_original=copy_original,
            force_rect_vals=force_rect_vals if use_force else None,
            force_page=int(force_page) if use_force else 0,
            progress_cb=progress_cb
        )

        dt = time.time() - t0
        progress.progress(1.0)
        status_box.empty()

        st.success(f"Listo. Tiempo: {dt:0.1f}s")
        st.subheader("Resumen")
        st.json(summary)

        st.subheader("Log (primeras filas)")
        st.dataframe(log_rows[:200], use_container_width=True)

        st.download_button(
            "⬇️ Descargar log CSV",
            data=log_csv_text.encode("utf-8"),
            file_name="duplicacion_log.csv",
            mime="text/csv"
        )

        st.caption(f"El log también queda guardado en DESTINO como: {os.path.join(dst_root, 'duplicacion_log.csv')}")