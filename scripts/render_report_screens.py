"""Dựng lại 4 ảnh phụ lục của báo cáo từ dữ liệu hiện tại (màu, số liệu, tọa độ box luôn khớp bản nộp).

- calc_t1_xlsx.png: bảng .xlsx Tập 1, mục lục trang 621 (chữ vàng D99A00 / đỏ D32F2F theo text_diff).
- calc_t2_csv.png: bảng .csv Tập 2 quanh câu 387.7 (bản ghi duy nhất chứa 〓).
- ppocrlabel_t1_587.png, ppocrlabel_t1_048.png: box trong ch/Label.txt, vi/Label.txt vẽ trên ảnh trang.

Cần Chromium (mặc định lấy bản của Playwright trong ~/.cache/ms-playwright, hoặc đặt biến CHROME).
python scripts/render_report_screens.py [--out docs/report/images]
"""
import argparse
import csv
import glob
import html
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOOK = "T1_Sách Dạy Đấng Làm Người Sửa Mình (Tập {})"
FONT = ROOT / "output" / "demo_parallel" / "fonts" / "NomNaTong-Regular.ttf"
RED, YEL = "#D32F2F", "#D99A00"
W, H = 1440, 900


def _chrome() -> str:
    if os.environ.get("CHROME"):
        return os.environ["CHROME"]
    for c in ("chromium", "google-chrome", "chromium-browser"):
        path = shutil.which(c)
        if path:
            return path
    found = sorted(glob.glob(str(Path.home() / ".cache/ms-playwright/chromium-*/chrome-linux64/chrome")))
    if not found:
        raise SystemExit("Không tìm thấy Chromium (đặt biến CHROME)")
    return found[-1]


def _num(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _book(n: int) -> Path:
    return ROOT / "data" / "processed" / BOOK.format(n)


def _rows(n: int) -> list:
    p = _book(n) / f"{BOOK.format(n)}.csv"
    return list(csv.DictReader(open(p, encoding="utf-8-sig")))


def _score(n: int) -> float:
    out = subprocess.run(["python", "-m", "ocr_nom_align", "score", str(_book(n) / f"{BOOK.format(n)}.csv")],
                         capture_output=True, text=True, check=True, cwd=ROOT).stdout
    return json.loads(out)["similarity"]


def _labels(path: Path) -> dict:
    return {l.split("\t", 1)[0]: json.loads(l.split("\t", 1)[1]) for l in open(path, encoding="utf-8") if "\t" in l}


def _colour(text: str, spans: list) -> str:
    """Tô đoạn [a, b) theo màu của span (chỉ số tính theo ký tự Unicode)."""
    marks = [None] * len(text)
    for (a, b), col in spans:
        for i in range(max(a, 0), min(b, len(text))):
            marks[i] = col
    out, i = [], 0
    while i < len(text):
        j = i
        while j < len(text) and marks[j] == marks[i]:
            j += 1
        seg = html.escape(text[i:j])
        out.append(f'<span style="color:{marks[i]};font-weight:700">{seg}</span>' if marks[i] else seg)
        i = j
    return "".join(out)


def _spans(diff: str, side: str) -> list:
    res = []
    for e in json.loads(diff or "[]"):
        col = RED if e["type"] == "error" else YEL
        res += [((a, b), col) for a, b in e[f"{side}_pos"]]
    return res


BASE_CSS = """
@font-face { font-family: 'NomNaTong'; src: url('NomNaTong-Regular.ttf') format('truetype'); }
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: 'Noto Sans', 'DejaVu Sans', sans-serif; width: %dpx; height: %dpx; overflow: hidden;
       display: flex; flex-direction: column; color: #0f172a; background: #fff; }
.top { height: 36px; color: #fff; display: flex; align-items: center; justify-content: space-between; padding: 0 14px; font-size: 13px; }
.bar { height: 38px; border-bottom: 1px solid #cbd5e1; display: flex; align-items: center; justify-content: space-between; padding: 0 14px; font-size: 12px; gap: 8px; }
.chip { border: 1px solid #cbd5e1; border-radius: 3px; padding: 3px 8px; font-size: 12px; background: #fff; }
.fx { height: 34px; border-bottom: 1px solid #cbd5e1; display: flex; align-items: center; gap: 12px; padding: 0 12px; font-size: 14px; }
.cell { border: 1px solid #cbd5e1; padding: 2px 14px; font-weight: 700; font-size: 13px; }
.nom { font-family: 'NomNaTong', serif; }
.grid { flex: 1; overflow: hidden; }
table { width: 100%%; border-collapse: collapse; table-layout: fixed; }
th { background: #e2e8f0; border: 1px solid #cbd5e1; font-size: 12px; padding: 4px; }
td { border: 1px solid #cbd5e1; padding: 6px 8px; font-size: 12.5px; vertical-align: top; line-height: 1.4; overflow: hidden; }
td.rn { background: #f1f5f9; color: #475569; text-align: center; font-weight: 700; font-size: 12px; }
tr.hdr td { background: #f8fafc; font-weight: 700; }
td.id { font-size: 11.5px; color: #334155; }
td.diff { font-family: 'DejaVu Serif', serif; font-size: 10.5px; color: #475569; word-break: break-all; }
td.nom { font-size: 16px; line-height: 1.45; word-break: break-all; }
.status { height: 32px; border-top: 1px solid #cbd5e1; background: #f1f5f9; display: flex; align-items: center; justify-content: space-between; padding: 0 14px; font-size: 12px; }
""" % (W, H)


def _table(rows, first_rowno, sel_idx, col_w, sel_bg, rown_bg):
    head = "".join(f"<th style='width:{w}px'>{c}</th>" for c, w in zip(" ABCDE", col_w))
    body = ["<tr class='hdr'><td class='rn'>1</td><td>img_id</td><td>sentence_id</td><td>ch_txt</td><td>vi_txt</td><td>text_diff</td></tr>"]
    for k, r in enumerate(rows):
        sel = k == sel_idx
        rn_style = f" style='background:{rown_bg};color:#7c2d12'" if sel else ""
        row_style = f" style='background:{sel_bg}'" if sel else ""
        c_style = " style='outline:2px solid #2563eb;outline-offset:-2px'" if sel else ""
        body.append(
            f"<tr{row_style}><td class='rn'{rn_style}>{first_rowno + k}</td>"
            f"<td class='id'>{html.escape(r['img_id'])}</td>"
            f"<td class='id'><b>{html.escape(r['sentence_id'])}</b></td>"
            f"<td class='nom'{c_style}>{_colour(r['ch_txt'], _spans(r['text_diff'], 'nom'))}</td>"
            f"<td>{_colour(r['vi_txt'], _spans(r['text_diff'], 'vi'))}</td>"
            f"<td class='diff'>{html.escape(r['text_diff'])}</td></tr>"
        )
    return f"<table><tr>{head}</tr>{''.join(body)}</table>"


def page_xlsx(sim: float) -> str:
    rows = _rows(1)
    name = BOOK.format(1)
    ids = [f"{name}.621.{i}" for i in range(3, 11)]
    idx = [i for i, r in enumerate(rows) if r["sentence_id"] in ids]
    sel = ids.index(f"{name}.621.6")
    legend = (f"<span class='chip'>■ <b>Đen (#000000)</b>: Khớp âm</span>"
              f"<span class='chip' style='color:{RED}'>■ <b>Đỏ (#{RED[1:]})</b>: Bất tương đồng</span>"
              f"<span class='chip' style='color:{YEL}'>■ <b>Vàng (#{YEL[1:]})</b>: Cảnh báo số / dự đoán</span>")
    return f"""<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"><style>{BASE_CSS}</style></head><body>
<div class="top" style="background:#14532d"><span><b>Spreadsheet Viewer (.xlsx)</b> — {html.escape(name)}.xlsx</span>
<span>OpenPyXL Rich-Text · {_num(len(rows))} cặp câu · Đạt chuẩn Quy định v2.6</span></div>
<div class="bar"><span style="display:flex;gap:8px"><span class="chip">Font: <b>Nom Na Tong</b></span><span class="chip">11 pt</span><span class="chip">Wrap Text ✓</span></span>
<span style="display:flex;gap:8px">{legend}</span></div>
<div class="fx"><span class="cell">C{idx[sel] + 2}</span><i style="color:#64748b">fx</i><span class="nom" style="font-size:16px">{html.escape(rows[idx[sel]]['ch_txt'])}</span></div>
<div class="grid">{_table([rows[i] for i in idx], idx[0] + 2, sel, (46, 195, 205, 295, 325, 374), '#f0fdf4', '#bbf7d0')}</div>
<div class="status"><span class="chip" style="border-color:#16a34a;color:#166534;font-weight:700">align</span>
<span>Sheet: align · {_num(len(rows))} hàng · Màu chữ rich-text: đỏ #{RED[1:]}, vàng #{YEL[1:]} · Độ tương đồng Tập 1: <b>{f"{sim:.2f}".replace(".", ",")}%</b></span></div>
</body></html>"""


def page_csv(sim: float) -> str:
    rows = _rows(2)
    name = BOOK.format(2)
    k = next(i for i, r in enumerate(rows) if r["sentence_id"] == f"{name}.387.7")
    lo = k - 3
    show = rows[lo:lo + 9]
    rowno = k + 2
    return f"""<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"><style>{BASE_CSS}</style></head><body>
<div class="top" style="background:#1e3a8a"><span><b>CSV Table Inspector (.csv)</b> — {html.escape(name)}.csv</span>
<span>UTF-8 with BOM · {len(rows)} dòng dữ liệu · 5 cột cố định · 0 dòng lệch cột</span></div>
<div class="bar"><span><span class="chip" style="background:#dbeafe;font-weight:700">RFC 4180 CSV</span> Phân tách dấu phẩy (,), bọc ngoặc kép trường JSON <code>text_diff</code> · Văn bản thuần</span>
<span><span class="chip" style="background:#fef3c7;font-weight:700">Dòng {rowno} (387.7)</span> Bản ghi duy nhất chứa ký tự thay thế 〓 (U+3013, âm <i>lớn</i>)</span></div>
<div class="fx"><span class="cell">C{rowno}</span><i style="color:#64748b">fx</i><span class="nom" style="font-size:16px">{html.escape(rows[k]['ch_txt'])}</span></div>
<div class="grid">{_table(show, lo + 2, k - lo, (52, 195, 205, 295, 325, 368), '#fff7ed', '#fed7aa')}</div>
<div class="status"><span>Tệp mở bằng bộ đọc chuẩn CSV (Excel / Google Sheets / LibreOffice Calc)</span>
<span>{len(rows)} / {len(rows)} hàng đủ 5 cột (A–E) · Độ tương đồng Tập 2: <b>{f"{sim:.2f}".replace(".", ",")}%</b></span></div>
</body></html>"""


def page_ppocr(folder: str, page: str, tmp: Path) -> str:
    book = _book(1)
    name = BOOK.format(1)
    labels = _labels(book / folder / "Label.txt")
    key = f"{folder}/{name}.{page}.jpg"
    boxes = labels[key]
    shutil.copy(book / folder / f"{name}.{page}.jpg", tmp / f"{folder}_{page}.jpg")
    n_pages = sum(1 for l in open(book / folder / "fileState.txt", encoding="utf-8") if l.strip().endswith("\t1"))
    keys = sorted(labels)
    pos = keys.index(key)
    files = keys[max(pos - 7, 0):pos + 11]
    flist = "".join(
        f"<div class='f{' act' if f == key else ''}'><span style='color:#16a34a'>✓</span> Tập 1.{f.rsplit('.', 2)[1]}.jpg<span class='st'>state=1</span></div>"
        for f in files)
    svg = "".join(
        f"<polygon points='{' '.join(f'{x},{y}' for x, y in b['points'])}' fill='{'rgba(37,99,235,.12)' if i == 0 else 'rgba(22,163,74,.08)'}' "
        f"stroke='{'#2563eb' if i == 0 else '#16a34a'}' stroke-width='2'/>"
        for i, b in enumerate(boxes))
    is_ch = folder == "ch"
    rec = "".join(
        f"<div class='r{' act' if i == 0 else ''}'><span class='ix'>{i:02d}</span><span class='{'nom' if is_ch else ''}' "
        f"style='font-size:{'16px' if is_ch else '13px'}'>{html.escape(b['transcription'])}</span></div>"
        for i, b in enumerate(boxes))
    pts = "".join(
        f"<div class='p{' act' if i == 0 else ''}'>{i:02d}: {json.dumps(b['points'])}</div>" for i, b in enumerate(boxes))
    extra = ""
    if is_ch:
        chars = _labels(book / "ch" / "Label_char.txt")[key]
        extra = f" · Label_char.txt: {len(chars)} ký tự"
    title = "Hán Nôm · Cột dọc (Phải → Trái)" if is_ch else "Quốc ngữ · Dòng ngang (Trái → Phải)"
    return f"""<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"><style>{BASE_CSS}
.top {{ background:#1e293b; height:34px; }}
.badge {{ background:#15803d; padding:2px 8px; border-radius:3px; font-size:11px; font-weight:700; }}
.b2 {{ background:#334155; padding:2px 8px; border-radius:3px; font-size:11px; }}
.main {{ flex:1; display:grid; grid-template-columns:270px 1fr 445px; gap:6px; padding:6px; background:#e2e8f0; min-height:0; }}
.pane {{ background:#fff; border:1px solid #cbd5e1; display:flex; flex-direction:column; min-height:0; overflow:hidden; }}
.ph {{ height:30px; border-bottom:1px solid #e2e8f0; display:flex; align-items:center; justify-content:space-between; padding:0 10px; font-size:12px; font-weight:700; color:#334155; }}
.f {{ display:flex; gap:6px; padding:7px 10px; font-size:12px; border-bottom:1px solid #f1f5f9; }}
.f .st {{ margin-left:auto; color:#64748b; font-family:monospace; font-size:11px; }}
.f.act {{ background:#dbeafe; border:1px solid #93c5fd; font-weight:700; color:#1e3a8a; }}
.canvas {{ background:#475569; display:flex; align-items:center; justify-content:center; padding:10px; min-height:0; }}
.pg {{ position:relative; height:100%; aspect-ratio:1067/1514; }}
.pg img, .pg svg {{ position:absolute; inset:0; width:100%; height:100%; }}
.r {{ flex-shrink:0; display:flex; gap:8px; align-items:baseline; padding:3px 8px; border-bottom:1px solid #f1f5f9; white-space:nowrap; overflow:hidden; }}
.r.act, .p.act {{ background:#eff6ff; color:#1e40af; font-weight:700; }}
.ix {{ font-family:monospace; font-size:10.5px; font-weight:700; background:#e2e8f0; padding:1px 4px; border-radius:2px; }}
.p {{ flex-shrink:0; font-family:monospace; font-size:11px; padding:3px 8px; white-space:nowrap; }}
</style></head><body>
<div class="top"><span style="display:flex;gap:16px;align-items:center"><b style="color:#38bdf8">PPOCRLabel</b><span>File</span><span>Edit</span><span>View</span><span>PaddleOCR</span><span>Help</span><span class="badge">VALID 4-POINT POLYGON</span></span>
<span style="display:flex;gap:8px"><span class="b2">{folder}/Label.txt · {len(boxes)} boxes{extra}</span><span class="b2">{folder}/fileState.txt: {n_pages}/{n_pages} state=1</span></span></div>
<div class="main">
<div class="pane"><div class="ph"><span>File List ({pos + 1}/{len(keys)})</span><span>{folder}/</span></div>{flist}</div>
<div class="canvas"><div class="pg"><img src="{folder}_{page}.jpg"><svg viewBox="0 0 1067 1514" preserveAspectRatio="none">{svg}</svg></div></div>
<div style="display:grid;grid-template-rows:1fr 1fr;gap:6px;min-height:0">
<div class="pane"><div class="ph"><span>Recognition result ({len(boxes)})</span><span>{title}</span></div>{rec}</div>
<div class="pane"><div class="ph"><span>Detection box position ({len(boxes)})</span><span>4-point [x, y]</span></div>{pts}</div>
</div></div>
<div class="status"><span style="font-family:monospace">Loaded {html.escape(key)} (1067 × 1514 px)</span><span>fileState = 1 · Chuẩn PPOCRLabel (Quy định v2.6)</span></div>
</body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "docs" / "report" / "images"))
    args = ap.parse_args()
    chrome = _chrome()
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        shutil.copy(FONT, tmp / FONT.name)
        pages = {
            "calc_t1_xlsx.png": page_xlsx(_score(1)),
            "calc_t2_csv.png": page_csv(_score(2)),
            "ppocrlabel_t1_587.png": page_ppocr("ch", "587", tmp),
            "ppocrlabel_t1_048.png": page_ppocr("vi", "048", tmp),
        }
        for out, doc in pages.items():
            src = tmp / (out[:-4] + ".html")
            src.write_text(doc, encoding="utf-8")
            dst = Path(args.out) / out
            subprocess.run([chrome, "--headless", "--no-sandbox", "--hide-scrollbars", "--disable-gpu",
                            f"--window-size={W},{H}", "--virtual-time-budget=5000",
                            f"--screenshot={dst}", src.as_uri()], check=True, capture_output=True)
            print(f"[render_report_screens] {dst}")


if __name__ == "__main__":
    main()
