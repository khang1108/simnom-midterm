"""Ôm box theo mực in: bỏ phần box dư so với chữ, nới phần box cắt mất chữ, chừa lề vài px.

- vi/Label.txt (dòng ngang): co box về vùng có mực của dòng, nới ra khi cạnh box cắt ngang chữ
  (không lấn sang box khác cùng dòng, không quá nửa khoảng cách tới dòng trên/dưới).
- ch/Label.txt (cột dọc): như trên theo chiều dọc; bỏ qua đường kẻ cột và khung trang.
- ch/Label_char.txt: dựng lại từ box cột đã ôm, cắt giữa hai chữ tại khe trống gần vị trí chia đều nhất
  (thay cho chia đều cứng), mỗi box chữ ôm mực trong đoạn của nó.
Mực = điểm tối hơn nền cục bộ (lọc trung vị) INK_DELTA mức xám, nên trang in mờ vẫn nhận đúng chữ, chữ in thấu
mặt sau thì không. Tự lặp tới khi box đứng yên, nên chạy lại cho cùng kết quả.

python scripts/fit_boxes.py [--book-dir DIR ...] [--dry-run]
"""
import argparse
import json
import re
from pathlib import Path

import numpy as np
from PIL import Image

BOOK = "T1_Sách Dạy Đấng Làm Người Sửa Mình (Tập {})"
PAD_X, PAD_Y = 7, 3          # lề quanh dòng Quốc ngữ
PAD_CH = 5                   # lề quanh cột Hán Nôm
PAD_CHAR = 3                 # lề quanh box từng chữ


def _read(path: Path) -> dict:
    pages = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "\t" in line:
            k, v = line.split("\t", 1)
            pages[k] = json.loads(v)
    return pages


def _write(path: Path, pages: dict) -> None:
    path.write_text("".join(f"{k}\t{json.dumps(v, ensure_ascii=False)}\n" for k, v in pages.items()), encoding="utf-8")


def _rect(b):
    xs = [p[0] for p in b["points"]]
    ys = [p[1] for p in b["points"]]
    return min(xs), min(ys), max(xs), max(ys)


def _pts(x0, y0, x1, y1):
    x0, y0, x1, y1 = (int(round(v)) for v in (x0, y0, x1, y1))
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


CUT_TOL = 1      # cạnh box có mực trong chừng này px -> cạnh đang cắt chữ, được nới ra
RULE_RUN = 75    # vệt mực dọc liền dài hơn (px) là đường kẻ cột, không phải nét chữ
INK_DELTA = 30   # mực = tối hơn nền giấy quanh đó ít nhất chừng này mức xám


def ink_mask(img: Image.Image) -> np.ndarray:
    """Mực = điểm tối hơn nền giấy cục bộ INK_DELTA mức. Nền = trung vị cửa sổ ~60px (tính trên ảnh thu 1/4),
    nên trang in mờ dần, vết ố loang vẫn tách đúng chữ; chữ in thấu từ mặt sau (rất nhạt) không bị tính."""
    from scipy.ndimage import median_filter

    gi = img.convert("L")
    g = np.asarray(gi, dtype=np.int16)
    small = np.asarray(gi.resize((max(1, gi.width // 4), max(1, gi.height // 4)), Image.Resampling.BILINEAR))
    bg = Image.fromarray(median_filter(small, size=15).astype(np.uint8)).resize(gi.size, Image.Resampling.BILINEAR)
    return g < np.asarray(bg, dtype=np.int16) - INK_DELTA


def _runs(flags: np.ndarray):
    """Các đoạn liên tiếp True: [(start, end_exclusive)]."""
    idx = np.flatnonzero(np.diff(np.concatenate(([0], flags.astype(np.int8), [0]))))
    return list(zip(idx[::2], idx[1::2]))


def _extent(flags: np.ndarray, seed_lo: int, seed_hi: int, gap: int):
    """Đoạn mực chứa vùng hạt giống [seed_lo, seed_hi), mở rộng ra hai phía qua khe trống <= gap."""
    runs = _runs(flags)
    inside = [r for r in runs if r[1] > seed_lo and r[0] < seed_hi]
    if not inside:
        return None
    lo, hi = inside[0][0], inside[-1][1]
    for a, b in reversed([r for r in runs if r[1] <= lo]):
        if lo - b > gap:
            break
        lo = a
    for a, b in [r for r in runs if r[0] >= hi]:
        if a - hi > gap:
            break
        hi = b
    return lo, hi


def _despeck(flags: np.ndarray, maxw: int, mingap: int) -> np.ndarray:
    """Bỏ đoạn mực lẻ rất hẹp (<= maxw) cách các đoạn khác hơn mingap ở cả hai phía (chấm bẩn, vết mọt)."""
    runs = _runs(flags)
    out = flags.copy()
    for k, (a, b) in enumerate(runs):
        left = a - runs[k - 1][1] if k else 10 ** 6
        right = runs[k + 1][0] - b if k + 1 < len(runs) else 10 ** 6
        if b - a <= maxw and left > mingap and right > mingap:
            out[a:b] = False
    return out


def _pad(flags: np.ndarray, off: int, a: int, b: int, pad: int):
    """Thêm lề quanh đoạn mực [a, b) nhưng không lấn vào mực bên ngoài (chữ kế bên); lề tối thiểu CUT_TOL+1."""
    idx = np.flatnonzero(flags) + off
    left, right = idx[idx < a], idx[idx >= b]
    pa = min(pad, max(CUT_TOL + 1, a - int(left.max()) - 1)) if len(left) else pad
    pb = min(pad, max(CUT_TOL + 1, int(right.min()) - b)) if len(right) else pad
    return a - pa, b + pb


def _clip_uncut(flags: np.ndarray, off: int, lo: int, hi: int, a: int, b: int):
    """[a, b) là đoạn mực đã nới; phía nào cạnh box [lo, hi) không cắt ngang mực thì lấy lại mép mực trong box."""
    inner = np.flatnonzero(flags[max(0, lo - off):hi - off]) + max(0, lo - off) + off
    if not len(inner):
        return a, b
    if not flags[max(0, lo - off):lo - off + CUT_TOL + 1].any():
        a = int(inner[0])
    if not flags[max(0, hi - off - CUT_TOL - 1):hi - off].any():
        b = int(inner[-1]) + 1
    return a, b


def _max_run(sub: np.ndarray) -> np.ndarray:
    """Độ dài vệt mực liền dài nhất theo chiều dọc của từng cột ảnh."""
    cur = np.zeros(sub.shape[1], dtype=np.int32)
    best = cur.copy()
    for row in sub:
        cur = (cur + 1) * row
        np.maximum(best, cur, out=best)
    return best


def _same_row(a, b) -> bool:
    """Hai box (x0,y0,x1,y1) cùng một dòng ngang: chồng nhau quá nửa chiều cao box thấp hơn."""
    ov = min(a[3], b[3]) - max(a[1], b[1])
    return ov > 0.5 * min(a[3] - a[1], b[3] - b[1])


def _same_col(a, b) -> bool:
    ov = min(a[2], b[2]) - max(a[0], b[0])
    return ov > 0.5 * min(a[2] - a[0], b[2] - b[0])


def fit_vi(ink: np.ndarray, rects: list) -> list:
    H, W = ink.shape
    out = []
    for i, (x0, y0, x1, y1) in enumerate(rects):
        h = max(8, y1 - y0)
        others = [r for j, r in enumerate(rects) if j != i]
        left_lim = max([0, x0 - 10 * h] + [r[2] + 1 for r in others if _same_row(r, rects[i]) and r[2] <= x0 + 2])
        right_lim = min([W, x1 + 10 * h] + [r[0] - 1 for r in others if _same_row(r, rects[i]) and r[0] >= x1 - 2])
        cy = (y0 + y1) / 2
        # dòng trên/dưới: tâm cách quá nửa chiều cao dòng (box số trang nằm chồng trong dòng mục lục không tính)
        above = [(r[1] + r[3]) / 2 for r in others if _same_col(r, rects[i]) and (r[1] + r[3]) / 2 < cy - h / 2]
        below = [(r[1] + r[3]) / 2 for r in others if _same_col(r, rects[i]) and (r[1] + r[3]) / 2 > cy + h / 2]
        top_lim = int(max([0, y0 - h // 4] + [(max(above) + cy) / 2 + 1 if above else 0]))
        bot_lim = int(min([H, y1 + h // 4] + [(min(below) + cy) / 2 - 1 if below else H]))
        c0, c1 = int(y0 + 0.25 * h), int(y1 - 0.25 * h)
        if right_lim - left_lim < 4 or c1 <= c0:
            out.append((x0, y0, x1, y1))
            continue
        # co: chỉ bỏ cột trống trên cả chiều cao box (chữ in lệch dòng vẫn giữ); bỏ vết bẩn lẻ ở hai đầu
        full = _despeck(ink[y0 + int(0.15 * h):y1 - int(0.15 * h), x0:x1].sum(0) >= 2, 3, h // 2)
        runs = _runs(full)
        if not runs:
            out.append((x0, y0, x1, y1))
            continue
        L, R = x0 + runs[0][0], x0 + runs[-1][1]
        # nới: chỉ phía nào cạnh box cắt ngang mực, nối tiếp qua khe trống <= 0.9 chiều cao dòng (dải giữa dòng).
        # Box đã ôm (cạnh cách chữ một khoảng lề) thì không nới nữa -> chạy lại cho cùng kết quả.
        cols = _despeck(ink[c0:c1, left_lim:right_lim].sum(0) >= 2, 3, h // 2)
        span = _extent(cols, max(0, L - left_lim), R - left_lim, gap=int(0.9 * h))
        if span is not None:
            if L - x0 <= CUT_TOL:
                L = min(L, left_lim + span[0])
            if x1 - R <= CUT_TOL:
                R = max(R, left_lim + span[1])
        rows = ink[top_lim:bot_lim, L:R].sum(1) >= 3
        vs = _extent(rows, c0 - top_lim, c1 - top_lim, gap=4)
        if vs:
            T, B = top_lim + vs[0], top_lim + vs[1]
            T, B = _clip_uncut(rows, top_lim, y0, y1, T, B)
        else:
            T, B = y0, y1
        L, R = _pad(cols, left_lim, L, R, PAD_X)
        T, B = _pad(rows, top_lim, T, B, PAD_Y)
        out.append((max(left_lim, L, 0), max(top_lim, T, 0), min(right_lim, R, W - 1), min(bot_lim, B, H - 1)))
    return out


def fit_ch(ink: np.ndarray, rects: list) -> list:
    H, W = ink.shape
    out = []
    for i, (x0, y0, x1, y1) in enumerate(rects):
        w = max(8, x1 - x0)
        others = [r for j, r in enumerate(rects) if j != i]
        top_lim = max([0, y0 - int(0.6 * w)] + [r[3] + 1 for r in others if _same_col(r, rects[i]) and r[3] <= y0 + 2])
        bot_lim = min([H, y1 + int(0.6 * w)] + [r[1] - 1 for r in others if _same_col(r, rects[i]) and r[1] >= y1 - 2])
        cx = (x0 + x1) / 2
        lefts = [(r[0] + r[2]) / 2 for r in others if _same_row(r, rects[i]) and (r[0] + r[2]) / 2 < cx]
        rights = [(r[0] + r[2]) / 2 for r in others if _same_row(r, rects[i]) and (r[0] + r[2]) / 2 > cx]
        left_lim = int(max([0, x0 - w // 2] + [(max(lefts) + cx) / 2 + 1 if lefts else 0]))
        right_lim = int(min([W, x1 + w // 2] + [(min(rights) + cx) / 2 - 1 if rights else W]))
        c0, c1 = int(x0 + 0.2 * w), int(x1 - 0.2 * w)
        if bot_lim - top_lim < 4 or c1 <= c0:
            out.append((x0, y0, x1, y1))
            continue
        # đường khung ngang / viền hoa văn: hàng ngoài box có mực phủ >= 30% ở cả cột này lẫn hai bên cột
        # -> rào chắn, không vượt qua (nét ngang của chữ 二, 三 chỉ nằm trong cột nên không tính)
        band_rows = slice(top_lim, bot_lim)
        mid = ink[band_rows, x0:x1].mean(1)
        lft = ink[band_rows, max(0, x0 - w):x0].mean(1) if x0 > 0 else mid
        rgt = ink[band_rows, x1:min(W, x1 + w)].mean(1) if x1 < W else mid
        bars = np.flatnonzero((mid >= 0.3) & (lft >= 0.3) & (rgt >= 0.3))
        rel0, rel1 = y0 - top_lim, y1 - top_lim
        up = bars[bars < rel0]
        down = bars[bars >= rel1]
        lo = int(up.max()) + 1 if len(up) else 0
        hi = int(down.min()) if len(down) else bot_lim - top_lim
        rows = np.zeros(bot_lim - top_lim, dtype=bool)
        rows[lo:hi] = ink[top_lim + lo:top_lim + hi, c0:c1].sum(1) >= 2
        rows = _despeck(rows, 2, w // 3)
        span = _extent(rows, max(lo, rel0), min(hi, rel1), gap=int(0.5 * w))
        if span is None:
            out.append((x0, y0, x1, y1))
            continue
        T, B = top_lim + span[0], top_lim + span[1]
        T, B = _clip_uncut(rows, top_lim, y0, y1, T, B)
        sub = ink[T:B, left_lim:right_lim]
        cols = sub.sum(0) >= 2
        cols &= _max_run(sub) <= RULE_RUN               # đường kẻ cột: vệt mực liền rất dài
        hs = _extent(cols, c0 - left_lim, c1 - left_lim, gap=2)
        if hs:
            L, R = left_lim + hs[0], left_lim + hs[1]
            L, R = _clip_uncut(cols, left_lim, x0, x1, L, R)
        else:
            L, R = x0, x1
        T, B = _pad(rows, top_lim, T, B, PAD_CH)
        if hs:
            L, R = _pad(cols, left_lim, L, R, PAD_CH)
        out.append((max(left_lim, L, 0), max(top_lim, T, 0), min(right_lim, R, W - 1), min(bot_lim, B, H - 1)))
    return out


def split_chars(ink: np.ndarray, rect, tokens: list) -> list:
    """Box từng chữ trong một cột: cắt tại khe ít mực nhất gần vị trí chia đều, rồi ôm mực từng đoạn."""
    x0, y0, x1, y1 = (int(v) for v in rect)
    n = len(tokens)
    prof = ink[y0:y1, x0:x1].sum(1).astype(float)
    pitch = (y1 - y0) / n
    cuts = [0]
    for k in range(1, n):
        ideal = k * pitch
        lo = int(max(cuts[-1] + 1, ideal - 0.3 * pitch))
        hi = int(min(len(prof) - (n - k), ideal + 0.3 * pitch))
        if hi <= lo:
            cuts.append(int(ideal))
            continue
        seg = prof[lo:hi + 1]
        best = np.flatnonzero(seg == seg.min())
        cuts.append(lo + int(best[np.argmin(np.abs(best + lo - ideal))]))
    cuts.append(y1 - y0)
    out = []
    for k in range(n):
        a, b = y0 + cuts[k], y0 + cuts[k + 1]
        sub = ink[a:b, x0:x1]
        rows, cols = np.flatnonzero(sub.sum(1) >= 1), np.flatnonzero(sub.sum(0) >= 1)
        if len(rows) and len(cols):
            ca, cb = a + rows[0] - PAD_CHAR, a + rows[-1] + 1 + PAD_CHAR
            cx0, cx1 = x0 + cols[0] - PAD_CHAR, x0 + cols[-1] + 1 + PAD_CHAR
        else:
            ca, cb, cx0, cx1 = a, b, x0, x1
        out.append((max(x0, cx0), max(y0, ca), min(x1, cx1), min(y1, cb)))
    return out


def _converge(fit, ink, rects, max_iter: int = 6) -> list:
    """Re-fit until boxes stop moving, so rerunning the tool is a no-op."""
    cur = [tuple(r) for r in rects]
    for _ in range(max_iter):
        nxt = [tuple(r) for r in fit(ink, cur)]
        if nxt == cur:
            break
        cur = nxt
    return cur


def fit_book(book_dir: Path, dry_run: bool = False) -> dict:
    stats = {}
    for folder, fit in (("vi", fit_vi), ("ch", fit_ch)):
        label = book_dir / folder / "Label.txt"
        if not label.exists():
            continue
        pages = _read(label)
        chars = _read(book_dir / "ch" / "Label_char.txt") if folder == "ch" else None
        changed = 0
        for key, boxes in pages.items():
            img = book_dir / folder / key.split("/", 1)[1]
            if not boxes or not img.exists():
                continue
            ink = ink_mask(Image.open(img))
            rects = [_rect(b) for b in boxes]
            new = _converge(fit, ink, rects)
            for b, r, o in zip(boxes, new, rects):
                changed += tuple(r) != tuple(o)
                b["points"] = _pts(*r)
            if chars is not None and key in chars:
                cb = []
                for b, r in zip(boxes, new):
                    toks = re.findall(r"\[MASK\]|\S", b["transcription"])
                    cb.extend(split_chars(ink, r, toks) if toks else [])
                if len(cb) == len(chars[key]):
                    for c, r in zip(chars[key], cb):
                        c["points"] = _pts(*r)
        stats[folder] = changed
        if not dry_run:
            _write(label, pages)
            if chars is not None:
                _write(book_dir / "ch" / "Label_char.txt", chars)
    return stats


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--book-dir", action="append")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    dirs = args.book_dir or [str(Path("data/processed") / BOOK.format(n)) for n in (1, 2)]
    for d in dirs:
        print(f"[fit_boxes] {Path(d).name}: {fit_book(Path(d), args.dry_run)}")


if __name__ == "__main__":
    main()
