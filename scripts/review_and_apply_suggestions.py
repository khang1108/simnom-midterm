"""Mark verified TOC warnings and scan-verified similarity suggestions, run `ocr-nom-align apply`, and export HTML visual review."""

from __future__ import annotations

import base64
import csv
import html
import io
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, List, Set, Tuple

from PIL import Image

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "tools" / "ocr-nom-align" / "src"))

from ocr_nom_align.tableio import COLUMNS, dump_diff, read_csv, render_xlsx
from ocr_nom_align.tokens import syllable_key

BOOKS = [
    ("T1", ROOT_DIR / "data" / "processed" / "T1_Sách Dạy Đấng Làm Người Sửa Mình (Tập 1)"),
    ("T2", ROOT_DIR / "data" / "processed" / "T1_Sách Dạy Đấng Làm Người Sửa Mình (Tập 2)"),
]
TOC_PREFIX = "T1_Sách Dạy Đấng Làm Người Sửa Mình (Tập 1)."
TOC_IMAGES = {f"{TOC_PREFIX}{pg}.jpg" for pg in ("624", "623", "622", "621", "620", "619", "618")}

# Scan-verified visual woodblock OCR fixes: (old_char, suggest_char, normalized_syllable_key)
VERIFIED_SIMILAR_FIXES: Set[Tuple[str, str, str]] = {
    ("嚉", "𡂳", syllable_key("rỗi")),
    ("𨇒", "𡂳", syllable_key("rỗi")),
    ("思", "芯", syllable_key("tăm")),
    ("答", "苓", syllable_key("lành")),
    ("調", "謳", syllable_key("âu")),
    ("諫", "謙", syllable_key("khiêm")),
    ("庫", "麻", syllable_key("mà")),
    ("山", "冉", syllable_key("nhiệm")),
    ("枚", "拘", syllable_key("câu")),
    ("瘠", "瘖", syllable_key("ốm")),
    ("羅", "囉", syllable_key("ra")),
    ("呦", "泑", syllable_key("au")),
    ("㛪", "𡞕", syllable_key("vợ")),
    ("絃", "𦍫", syllable_key("chiên")),
    ("僊", "偃", syllable_key("gìn")),
    ("洽", "泠", syllable_key("lạnh")),
    ("職", "識", syllable_key("sấm")),
}


def mark_verified_reviews(csv_path: Path, is_t1: bool) -> Dict[str, int]:
    rows = read_csv(csv_path)
    stats = {"toc_warns": 0, "accepted_marked": 0, "rejected_left": 0}
    for r in rows:
        if r["text_diff"] == "null":
            continue
        diff = json.loads(r["text_diff"])
        changed = False
        is_toc_row = is_t1 and r["img_id"] in TOC_IMAGES
        for el in diff:
            if el.get("type") != "warn":
                continue
            if "suggest" in el:
                triple = (el.get("nom_sub_text", ""), el.get("suggest", ""), syllable_key(el.get("vi_sub_text", "")))
                if triple in VERIFIED_SIMILAR_FIXES:
                    el["reviewed"] = 1
                    stats["accepted_marked"] += 1
                    changed = True
                else:
                    el["reviewed"] = 0
                    stats["rejected_left"] += 1
            elif is_toc_row and el.get("reviewed") != 1:
                el["reviewed"] = 1
                stats["toc_warns"] += 1
                changed = True
        if changed:
            r["text_diff"] = dump_diff(diff)

    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(COLUMNS)
        w.writerows([r[c] for c in COLUMNS] for r in rows)
    return stats


def run_official_apply(book_dir: Path, book_name: str) -> Dict[str, object]:
    csv_path = book_dir / f"{book_name}.csv"
    xlsx_path = book_dir / f"{book_name}.xlsx"
    ch_label = book_dir / "ch" / "Label.txt"
    vi_label = book_dir / "vi" / "Label.txt"
    ch_char = book_dir / "ch" / "Label_char.txt"
    image_map = book_dir / f"{book_name}_image_map.json"
    extras_dir = book_dir.parent / "_extras" / book_name
    extras_report = extras_dir / f"{book_name}_align_report.json"
    local_report = book_dir / f"{book_name}_align_report.json"

    # Re-render xlsx so it matches updated reviewed flags before apply runs check_text_sync/check
    render_xlsx(csv_path, xlsx_path)

    if extras_report.is_file():
        shutil.copy2(extras_report, local_report)

    cmd = [
        sys.executable, "-m", "ocr_nom_align", "apply",
        str(csv_path),
        "--ch", str(ch_label),
        "--vi", str(vi_label),
        "--ch-char", str(ch_char),
        "--xlsx", str(xlsx_path),
        "--image-map", str(image_map),
        "--accept", "reviewed",
        "--reject-rest",
        "--in-place",
    ]
    missing_dir = book_dir / "missing" / "ch"
    if missing_dir.is_dir():
        cmd.extend(["--missing-ch", str(missing_dir), "--missing-vi", str(missing_dir)])

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT_DIR / "tools" / "ocr-nom-align" / "src")
    proc = subprocess.run(cmd, cwd=str(ROOT_DIR), env=env, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"apply failed on {book_name}:\n{proc.stdout}\n{proc.stderr}")

    rep_data = {}
    if local_report.is_file():
        rep_data = json.loads(local_report.read_text(encoding="utf-8"))
        extras_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(local_report), str(extras_report))

    # Clean up .bak / .tmp files inside book_dir so package_submission stays spotless
    for stale in list(book_dir.rglob("*.bak")) + list(book_dir.rglob("*.tmp")):
        stale.unlink(missing_ok=True)

    return {"stdout": proc.stdout.strip(), "report": rep_data}


def build_manual_review_html(out_html: Path) -> None:
    """Export lightweight visual review sheet for remaining red error characters."""
    cards: List[str] = []
    for tag, bdir in BOOKS:
        bname = bdir.name
        csv_path = bdir / f"{bname}.csv"
        rows = read_csv(csv_path)
        char_pages = {
            line.split("\t")[0].split("/")[-1]: json.loads(line.split("\t", 1)[1])
            for line in (bdir / "ch" / "Label_char.txt").read_text(encoding="utf-8").splitlines()
            if "\t" in line
        }
        red_counts: Counter[Tuple[str, str]] = Counter()
        samples: Dict[Tuple[str, str], Tuple[str, str, str, str]] = {}
        for r in rows:
            if r["text_diff"] == "null":
                continue
            for el in json.loads(r["text_diff"]):
                if el.get("type") != "error":
                    continue
                nt = el.get("nom_sub_text", "")
                vt = el.get("vi_sub_text", "").strip().lower()
                if len(nt) == 1 and vt:
                    k = (nt, vt)
                    red_counts[k] += 1
                    samples.setdefault(k, (r["img_id"], r["sentence_id"], r["ch_txt"], r["vi_txt"]))

        top_items = red_counts.most_common(40)
        img_cache: Dict[str, Image.Image] = {}
        rows_html: List[str] = []
        for (nt, vt), cnt in top_items:
            img_id, sid, ch_txt, vi_txt = samples[(nt, vt)]
            b64 = ""
            bxs = [b for b in char_pages.get(img_id, []) if b.get("transcription") == nt]
            img_p = bdir / "ch" / img_id
            if bxs and img_p.is_file():
                im = img_cache.get(img_id)
                if im is None:
                    im = Image.open(img_p)
                    img_cache[img_id] = im
                pts = bxs[0]["points"]
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                crop = im.crop((max(0, min(xs) - 5), max(0, min(ys) - 5), min(im.width, max(xs) + 5), min(im.height, max(ys) + 5)))
                crop.thumbnail((48, 48))
                buf = io.BytesIO()
                crop.save(buf, format="JPEG", quality=75)
                b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            thumb = f'<img src="data:image/jpeg;base64,{b64}" width="44" height="44" />' if b64 else "-"
            rows_html.append(
                f"<tr><td>{thumb}</td><td style='font-size:20px'>{html.escape(nt)}</td>"
                f"<td><code>{html.escape(vt)}</code></td><td>{cnt}</td>"
                f"<td><code>{html.escape(sid.split('.')[-2] + '.' + sid.split('.')[-1])}</code></td>"
                f"<td style='font-size:12px'>{html.escape(vi_txt[:90])}</td></tr>"
            )
        cards.append(
            f"<h2>{tag}: {html.escape(bname)} (Top 40 cặp đỏ 1-1 còn lại)</h2>"
            f"<table><thead><tr><th>Ảnh gốc</th><th>OCR Nôm</th><th>Quốc ngữ</th><th>Số lần</th><th>Ví dụ</th><th>Ngữ cảnh</th></tr></thead>"
            f"<tbody>{''.join(rows_html)}</tbody></table>"
        )

    doc = (
        "<!doctype html><meta charset='utf-8'><title>Manual Review Red Chars</title>"
        "<style>body{font-family:sans-serif;margin:20px;background:#f8fafc}table{border-collapse:collapse;width:100%;background:#fff;margin-bottom:24px}th,td{border:1px solid #cbd5e1;padding:6px 10px;text-align:left}th{background:#f1f5f9}</style>"
        "<h1>Danh sách chữ đỏ còn lại cần rà soát thủ công (nếu muốn)</h1>"
        + "".join(cards)
    )
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(doc, encoding="utf-8")


def main() -> None:
    for tag, bdir in BOOKS:
        bname = bdir.name
        csv_path = bdir / f"{bname}.csv"
        rev_stats = mark_verified_reviews(csv_path, is_t1=(tag == "T1"))
        res = run_official_apply(bdir, bname)
        rep = res["report"]
        print(
            f"[{tag}] review={rev_stats} | apply: {res['stdout']} | "
            f"accepted={rep.get('suggestions_accepted')} rejected={rep.get('suggestions_rejected')}"
        )

    build_manual_review_html(ROOT_DIR / "output" / "manual_review_red_chars.html")
    print("Wrote output/manual_review_red_chars.html")


if __name__ == "__main__":
    main()
