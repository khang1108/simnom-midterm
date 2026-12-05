"""Áp các sửa thủ công đã rà soát (configs/manual_fixes.csv) vào ch/Label.txt, ch/Label_char.txt, vi/Label.txt.

Mỗi dòng CSV: book,folder,image,line,pos,old,new,note
- book: 1 | 2; folder: ch | vi; image: tên ảnh; line: chỉ số box trong Label.txt của ảnh;
- pos: vị trí ký tự (code point) của `old` trong transcription của box đó.
- ch: `old`/`new` đúng 1 chữ (giữ khớp với box từng chữ trong Label_char.txt).
Chạy lại an toàn: chỗ đã là `new` thì bỏ qua; chỗ không còn là `old` thì báo lỗi và không ghi file đó.

python scripts/apply_manual_fixes.py [--book-dir DIR ...] [--fixes configs/manual_fixes.csv]
"""
import argparse
import csv
import json
import sys
from pathlib import Path

FIXES = Path("configs/manual_fixes.csv")
BOOK = "T1_Sách Dạy Đấng Làm Người Sửa Mình (Tập {})"


def _read(path: Path) -> dict:
    pages = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "\t" in line:
            k, v = line.split("\t", 1)
            pages[k] = json.loads(v)
    return pages


def _write(path: Path, pages: dict) -> None:
    path.write_text("".join(f"{k}\t{json.dumps(v, ensure_ascii=False)}\n" for k, v in pages.items()), encoding="utf-8")


def _at(t: str, pos: int, s: str, word: bool) -> bool:
    """`s` nằm ở `pos`; với vi phải hết từ (để 'lắm' không khớp nhầm 'lắmm', 'bở' không khớp 'bởi')."""
    end = pos + len(s)
    return t[pos:end] == s and (not word or not s[-1:].isalpha() or end == len(t) or not t[end].isalpha())


def apply_fixes(book_dir: Path, rows: list) -> tuple:
    done = skipped = 0
    errors = []
    for folder in ("ch", "vi"):
        # cùng box: sửa từ cuối về đầu để sửa đổi độ dài không làm lệch `pos` của chỗ khác
        todo = sorted((r for r in rows if r["folder"] == folder),
                      key=lambda r: (r["image"], int(r["line"]), -int(r["pos"])))
        label = Path(book_dir) / folder / "Label.txt"
        if not todo or not label.exists():
            continue
        pages = _read(label)
        chars = _read(Path(book_dir) / "ch" / "Label_char.txt") if folder == "ch" else None
        n_err = len(errors)
        for r in todo:
            key, li, pos, old, new = f"{folder}/{r['image']}", int(r["line"]), int(r["pos"]), r["old"], r["new"]
            boxes = pages.get(key)
            if boxes is None or li >= len(boxes):
                errors.append(f"{key} box {li}: không có")
                continue
            t = boxes[li]["transcription"]
            # lần chạy lại: các sửa đứng trước trong cùng box đã làm dịch vị trí đi `shift`
            shift = sum(len(x["new"]) - len(x["old"]) for x in todo
                        if (x["image"], x["line"]) == (r["image"], r["line"]) and int(x["pos"]) < pos)
            if not _at(t, pos, old, folder == "vi"):
                if _at(t, pos + shift, new, folder == "vi"):
                    skipped += 1
                else:
                    errors.append(f"{key} box {li} pos {pos}: cần '{old}', thấy '{t[pos:pos + len(old) + 3]}'")
                continue
            if folder == "ch":
                if len(old) != 1 or len(new) != 1:
                    errors.append(f"{key} box {li} pos {pos}: ch chỉ sửa đúng 1 chữ")
                    continue
                cb = chars[key][sum(len(b["transcription"]) for b in boxes[:li]) + pos]
                if cb["transcription"] != old:
                    errors.append(f"{key} box {li} pos {pos}: Label_char.txt lệch ('{cb['transcription']}')")
                    continue
                cb["transcription"] = new
            boxes[li]["transcription"] = t[:pos] + new + t[pos + len(old):]
            done += 1
        if len(errors) > n_err:
            continue
        _write(label, pages)
        if chars is not None:
            _write(Path(book_dir) / "ch" / "Label_char.txt", chars)
    return done, skipped, errors


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--book-dir", action="append")
    ap.add_argument("--fixes", default=str(FIXES))
    args = ap.parse_args()
    rows = list(csv.DictReader(open(args.fixes, encoding="utf-8")))
    dirs = args.book_dir or [str(Path("data/processed") / BOOK.format(n)) for n in (1, 2)]
    bad = False
    for d in dirs:
        n = "2" if "(Tập 2)" in d else "1"
        done, skipped, errors = apply_fixes(Path(d), [r for r in rows if r["book"] == n])
        print(f"[manual_fixes] {Path(d).name}: sửa {done}, đã có sẵn {skipped}, lỗi {len(errors)}")
        for e in errors:
            print("   ", e)
        bad |= bool(errors)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
