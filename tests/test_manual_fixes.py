import json

from scripts.apply_manual_fixes import apply_fixes


def _label(path, key, texts):
    boxes = [{"transcription": t, "points": [[0, 0], [1, 0], [1, 1], [0, 1]]} for t in texts]
    path.write_text(f"{key}\t{json.dumps(boxes, ensure_ascii=False)}\n", encoding="utf-8")


def _texts(path):
    return [b["transcription"] for b in json.loads(path.read_text(encoding="utf-8").split("\t", 1)[1])]


def test_apply_fixes_order_rerun_and_chars(tmp_path):
    (tmp_path / "vi").mkdir()
    (tmp_path / "ch").mkdir()
    _label(tmp_path / "vi" / "Label.txt", "vi/p.jpg", ["thì bở phạm lắmm, bở i tội"])
    _label(tmp_path / "ch" / "Label.txt", "ch/q.jpg", ["几答", "麻"])
    _label(tmp_path / "ch" / "Label_char.txt", "ch/q.jpg", ["几", "答", "麻"])
    row = lambda folder, image, line, pos, old, new: dict(folder=folder, image=image, line=line, pos=pos, old=old, new=new)
    rows = [row("vi", "p.jpg", 0, 4, "bở", "bởi"), row("vi", "p.jpg", 0, 12, "lắmm", "lắm"),
            row("vi", "p.jpg", 0, 18, "bở i", "bởi"), row("ch", "q.jpg", 0, 1, "答", "苓")]

    assert apply_fixes(tmp_path, rows) == (4, 0, [])
    assert _texts(tmp_path / "vi" / "Label.txt") == ["thì bởi phạm lắm, bởi tội"]
    assert _texts(tmp_path / "ch" / "Label.txt") == ["几苓", "麻"]
    assert _texts(tmp_path / "ch" / "Label_char.txt") == ["几", "苓", "麻"]

    assert apply_fixes(tmp_path, rows) == (0, 4, [])  # chạy lại: không sửa chồng ("bởi" không thành "bởii")
    assert _texts(tmp_path / "vi" / "Label.txt") == ["thì bởi phạm lắm, bởi tội"]


def test_box_edits_drop_and_split_then_rerun(tmp_path):
    (tmp_path / "vi").mkdir()
    _label(tmp_path / "vi" / "Label.txt", "vi/p.jpg", ["một hai", "ma", "ba bốn năm sáu", "bẩy"])
    pts = lambda y: [[0, y], [1, y], [1, y + 1], [0, y + 1]]
    edits = [dict(image="p.jpg", match=["ma"], replace=[]),
             dict(image="p.jpg", match=["ba bốn năm sáu"],
                  replace=[dict(transcription="ba bốn", points=pts(2)), dict(transcription="năm sáu", points=pts(3))])]
    # `line` của manual_fixes tính sau khi sửa cấu trúc box
    rows = [dict(folder="vi", image="p.jpg", line=3, pos=0, old="bẩy", new="bảy")]
    assert apply_fixes(tmp_path, rows, edits) == (3, 0, [])
    assert _texts(tmp_path / "vi" / "Label.txt") == ["một hai", "ba bốn", "năm sáu", "bảy"]
    assert apply_fixes(tmp_path, rows, edits) == (0, 3, [])
    assert _texts(tmp_path / "vi" / "Label.txt") == ["một hai", "ba bốn", "năm sáu", "bảy"]
