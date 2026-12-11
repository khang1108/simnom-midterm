import json

import numpy as np
from PIL import Image

from scripts.fit_boxes import _converge, fit_book, fit_ch, fit_vi, ink_mask


def _page(w=400, h=300):
    return np.full((h, w), 255, np.uint8)


def test_vi_box_shrinks_to_text_and_extends_over_cut_glyph():
    a = _page()
    a[100:120, 50:300] = 0                       # một dòng chữ
    ink = ink_mask(Image.fromarray(a))
    # box quá dư bên trái, cắt mất chữ bên phải
    (x0, y0, x1, y1), = _converge(fit_vi, ink, [(10, 90, 280, 130)])
    assert 40 <= x0 < 50 and 300 < x1 <= 310     # ôm mực + lề vài px
    assert 95 <= y0 < 100 and 120 < y1 <= 125


def test_ch_column_widened_to_cover_ink():
    a = _page()
    for y in range(40, 260, 40):                 # một cột 6 chữ rời nhau
        a[y:y + 30, 100:130] = 0
    ink = ink_mask(Image.fromarray(a))
    (x0, y0, x1, y1), = _converge(fit_ch, ink, [(108, 30, 124, 290)])
    assert x0 < 100 and x1 > 130                 # không cắt mất nét hai bên
    assert 30 <= y0 < 40 and 270 < y1 <= 280     # bỏ phần dư trên/dưới


def test_fit_book_is_idempotent(tmp_path):
    book = tmp_path / "book"
    for f in ("vi", "ch"):
        (book / f).mkdir(parents=True)
    a = _page()
    a[100:120, 50:300] = 0
    Image.fromarray(a).save(book / "vi" / "p.jpg")
    c = _page()
    c[40:100, 100:130] = 0
    c[110:170, 100:130] = 0
    Image.fromarray(c).save(book / "ch" / "p.jpg")

    def entry(folder, boxes):
        return f"{folder}/p.jpg\t" + json.dumps(boxes, ensure_ascii=False) + "\n"

    def box(t, x0, y0, x1, y1):
        return {"transcription": t, "points": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]], "difficult": False}

    (book / "vi" / "Label.txt").write_text(entry("vi", [box("dòng", 10, 90, 280, 130)]), encoding="utf-8")
    (book / "ch" / "Label.txt").write_text(entry("ch", [box("天地", 108, 30, 124, 180)]), encoding="utf-8")
    (book / "ch" / "Label_char.txt").write_text(
        entry("ch", [box("天", 108, 30, 124, 105), box("地", 108, 105, 124, 180)]), encoding="utf-8")

    assert fit_book(book) == {"vi": 1, "ch": 1}
    chars = json.loads((book / "ch" / "Label_char.txt").read_text(encoding="utf-8").split("\t", 1)[1])
    (c0, c1) = [c["points"] for c in chars]
    assert c0[2][1] <= 110 and c1[0][1] >= 100   # cắt giữa hai chữ tại khe trống
    snap = {f: (book / f / "Label.txt").read_text(encoding="utf-8") for f in ("vi", "ch")}
    assert fit_book(book) == {"vi": 0, "ch": 0}
    assert snap == {f: (book / f / "Label.txt").read_text(encoding="utf-8") for f in ("vi", "ch")}
