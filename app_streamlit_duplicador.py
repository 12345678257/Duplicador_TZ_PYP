# -*- coding: utf-8 -*-
# app_streamlit_zip_pyp.py
# Streamlit Cloud-friendly: Upload ZIP (carpeta TAZ_PYP), procesa y entrega ZIP de salida con misma estructura.
#
# requirements.txt:
#   streamlit
#   pymupdf

from __future__ import annotations

import os
import re
import io
import csv
import time
import zipfile
import shutil
import tempfile
import unicodedata
import traceback

import streamlit as st
import fitz  # PyMuPDF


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


def norm_word(s: str) -> str:
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = s.upper().strip()
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"^[^A-Z0-9]+|[^A-Z0-9]+$", "", s)
    return s


def should_skip_generated(pdf_path: str) -> bool:
    u = os.path.basename(pdf_path).upper()
    return ("_PROMOCION_Y_PREVENCION" in u) or ("_TAMIZAJE" in u)


def iter_pdfs(root: str) -> list[str]:
    pdfs = []
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            if fn.lower().endswith(".pdf"):
                pdfs.append(os.path.join(dirpath, fn))
    return pdfs


def safe_extract_zip(zip_bytes: bytes, extract_to: str) -> None:
    """Evita Zip Slip y extrae de forma segura."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as z:
        for member in z.infolist():
            # Bloquear rutas absolutas o ..\
            member_path = member.filename.replace("\\", "/")
            if member_path.startswith("/") or ".." in member_path.split("/"):
                raise ValueError(f"ZIP inseguro (ruta inválida): {member.filename}")
        z.extractall(extract_to)


def detect_single_top_dir(root: str) -> str:
    """Si el ZIP trae una carpeta raíz única, úsala como src_root."""
    items = [p for p in os.listdir(root) if not p.startswith("__MACOSX")]
    if len(items) == 1:
        only = os.path.join(root, items[0])
        if os.path.isdir(only):
            return only
    return root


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
    words = page.get_text("words")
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
    doc = fitz.open(in_pdf)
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

    doc.save(out_pdf)
    doc.close()
    return True, ("OK_FORCE" if used_force else "OK")


def zip_dir(folder: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for dirpath, _, filenames in os.walk(folder):
            for fn in filenames:
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, folder)
                z.write(full, rel)
    buf.seek(0)
    return buf.read()


def process_zip(zip_bytes: bytes, dry_run: bool, overwrite: bool, copy_original: bool,
                use_force: bool, force_rect_vals: list[float] | None, force_page: int,
                progress_cb=None) -> tuple[dict, bytes, str]:
    """
    Retorna: (summary, out_zip_bytes, log_csv_text)
    """
    with tempfile.TemporaryDirectory() as tmp:
        src_extract = os.path.join(tmp, "src")
        dst_root = os.path.join(tmp, "dst")
        os.makedirs(src_extract, exist_ok=True)
        os.makedirs(dst_root, exist_ok=True)

        safe_extract_zip(zip_bytes, src_extract)
        src_root = detect_single_top_dir(src_extract)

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

        force_rect = None
        if use_force and force_rect_vals and len(force_rect_vals) == 4:
            force_rect = fitz.Rect(*force_rect_vals)

        log_path = os.path.join(dst_root, "duplicacion_log.csv")
        with open(log_path, "w", newline="", encoding="utf-8") as f:
            wr = csv.writer(f)
            wr.writerow(["pdf_origen_rel", "pdf_salida_rel", "titulo_nuevo", "status", "detalle"])

            total_steps = max(1, len(pdfs) * 2)
            step = 0

            for pdf in sorted(pdfs):
                rel = os.path.relpath(pdf, src_root)
                rel_dir = os.path.dirname(rel)
                dst_dir = os.path.join(dst_root, rel_dir)
                os.makedirs(dst_dir, exist_ok=True)

                # opcional: copiar original al destino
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
                            wr.writerow([rel, os.path.relpath(dst_original, dst_root), "", "ERROR", f"copy_original: {e}"])

                for title, suffix in LABELS:
                    summary["copias_intentadas"] += 1
                    stem = os.path.splitext(os.path.basename(pdf))[0]
                    out_pdf = os.path.join(dst_dir, f"{stem}_{suffix}.pdf")
                    out_rel = os.path.relpath(out_pdf, dst_root)

                    if os.path.exists(out_pdf) and (not overwrite):
                        summary["skip"] += 1
                        wr.writerow([rel, out_rel, title, "SKIP", "Ya existe en destino"])
                    else:
                        try:
                            if dry_run:
                                wr.writerow([rel, out_rel, title, "DRY_RUN", "Simulación"])
                            else:
                                changed, msg = make_variant(pdf, out_pdf, title, force_rect=force_rect, force_page=force_page)
                                if changed:
                                    summary["ok"] += 1
                                    wr.writerow([rel, out_rel, title, "OK", msg])
                                else:
                                    summary["no_match"] += 1
                                    wr.writerow([rel, out_rel, title, "NO_MATCH", msg])
                        except Exception as e:
                            summary["errores"] += 1
                            tb = traceback.format_exc(limit=2)
                            wr.writerow([rel, out_rel, title, "ERROR", f"{e} | {tb}"])

                    step += 1
                    if progress_cb:
                        progress_cb(step / total_steps, rel, title)

        # Generar ZIP salida
        if dry_run:
            # Si es dry-run, igual entregamos un zip con solo el log
            out_zip = zip_dir(dst_root)
        else:
            out_zip = zip_dir(dst_root)

        with open(log_path, "r", encoding="utf-8") as f:
            log_csv_text = f.read()

        return summary, out_zip, log_csv_text


# ---------------- UI ----------------
st.set_page_config(page_title="Duplicador PYP (ZIP)", layout="wide")
st.title("Duplicar soportes PYP (Cloud): sube ZIP → procesa → descarga ZIP")

st.info(
    "En Streamlit Cloud NO existen rutas tipo C:\\\\... de tu PC. "
    "Aquí debes subir un ZIP con tu carpeta (por ejemplo TAZ_PYP)."
)

zip_file = st.file_uploader("Sube el ZIP de ORIGEN (ej: TAZ_PYP.zip)", type=["zip"])

col1, col2, col3 = st.columns(3)
with col1:
    dry_run = st.checkbox("Dry-run (no crear PDFs)", value=False)
with col2:
    overwrite = st.checkbox("Overwrite (sobrescribir)", value=False)
with col3:
    copy_original = st.checkbox("Copiar también el PDF original al destino", value=False)

st.subheader("Fallback para PDFs escaneados (opcional)")
use_force = st.checkbox("Usar force-rect (si NO_MATCH alto)", value=False)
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

run_btn = st.button("🚀 Procesar ZIP", type="primary", disabled=(zip_file is None))

progress = st.progress(0)
status_box = st.empty()

if run_btn and zip_file is not None:
    zip_bytes = zip_file.read()
    t0 = time.time()

    def progress_cb(frac, rel_pdf, title):
        progress.progress(min(1.0, max(0.0, float(frac))))
        status_box.write(f"**Procesando:** {rel_pdf} → {title}")

    try:
        summary, out_zip_bytes, log_csv_text = process_zip(
            zip_bytes=zip_bytes,
            dry_run=dry_run,
            overwrite=overwrite,
            copy_original=copy_original,
            use_force=use_force,
            force_rect_vals=force_rect_vals,
            force_page=int(force_page),
            progress_cb=progress_cb
        )

        dt = time.time() - t0
        progress.progress(1.0)
        status_box.empty()

        st.success(f"Listo. Tiempo: {dt:0.1f}s")
        st.subheader("Resumen")
        st.json(summary)

        st.download_button(
            "⬇️ Descargar ZIP de salida (estructura + PDFs + log)",
            data=out_zip_bytes,
            file_name="SALIDA_PYP.zip",
            mime="application/zip"
        )

        st.download_button(
            "⬇️ Descargar log CSV",
            data=log_csv_text.encode("utf-8"),
            file_name="duplicacion_log.csv",
            mime="text/csv"
        )

        st.caption("TIP: extrae SALIDA_PYP.zip en tu PC y tendrás la misma estructura de carpetas con las copias generadas.")

    except Exception as e:
        st.error(f"Error procesando ZIP: {e}")
        st.code(traceback.format_exc())
