import ctypes
import os
import re
import json
import logging
import statistics
import subprocess
import tempfile
import unicodedata
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple
import numpy as np
from src.aligner.dp_align import PhoneticDPAligner
from src.dict_engine.lookup import DictionaryLookup
from src.ocr.ppocr_adapter import PPOCRAdapter
from src.segmenter import (
    TextCleaner,
    PageStitcher,
    RegexSentenceSplitter,
    StatisticalSBDSplitter
)
from src.evaluator.exporter import AlignmentExporter

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

# Khớp số trang / tiêu đề Quốc ngữ dạng "- 48 - (589 )" hoặc "- ĐỒ - (58¿ )" ở mép trên/dưới
_VI_HEADER_PATTERN = re.compile(r"^[-–—]\s*[^-\s]{1,8}\s*[-–—]\s*\([^)]{1,12}\)\s*$")
_VI_NUM_HEADER_PATTERN = re.compile(r"^[-–—\s\d()¿/]+$")

_DENSE_DP_C_SRC = r"""
#include <stdint.h>
#include <stdlib.h>

int dense_dp(int n, int m, const uint8_t *cost, uint8_t *bt) {
    size_t w = (size_t)m + 1;
    int32_t *prev = (int32_t *)malloc(w * sizeof(int32_t));
    int32_t *curr = (int32_t *)malloc(w * sizeof(int32_t));
    if (!prev || !curr) {
        free(prev);
        free(curr);
        return -1;
    }
    prev[0] = 0;
    bt[0] = 0;
    for (int j = 1; j <= m; ++j) {
        prev[j] = j;
        bt[j] = 3;
    }
    for (int i = 1; i <= n; ++i) {
        curr[0] = i;
        bt[(size_t)i * w] = 2;
        const uint8_t *c_row = cost + (size_t)(i - 1) * (size_t)m;
        uint8_t *b_row = bt + (size_t)i * w;
        for (int j = 1; j <= m; ++j) {
            int best = prev[j - 1] + (int)c_row[j - 1];
            uint8_t op = 1;
            int up = prev[j] + 1;
            if (up < best) {
                best = up;
                op = 2;
            }
            int left = curr[j - 1] + 1;
            if (left < best) {
                best = left;
                op = 3;
            }
            curr[j] = best;
            b_row[j] = op;
        }
        int32_t *tmp = prev;
        prev = curr;
        curr = tmp;
    }
    free(prev);
    free(curr);
    return 0;
}
"""

_DENSE_DP_KERNEL = None
_DENSE_DP_TRIED = False


def _get_dense_dp_kernel():
    """Biên dịch và nạp kernel C Dense DP một lần vào /tmp để tránh OOM/chậm trên Python thuần."""
    global _DENSE_DP_KERNEL, _DENSE_DP_TRIED
    if _DENSE_DP_TRIED:
        return _DENSE_DP_KERNEL
    _DENSE_DP_TRIED = True
    so_path = Path(tempfile.gettempdir()) / "sinom_dense_dp.so"
    if not so_path.is_file():
        c_path = Path(tempfile.gettempdir()) / "sinom_dense_dp.c"
        c_path.write_text(_DENSE_DP_C_SRC, encoding="utf-8")
        try:
            subprocess.run(
                ["gcc", "-O3", "-shared", "-fPIC", str(c_path), "-o", str(so_path)],
                check=True,
                capture_output=True,
            )
        except Exception as exc:
            logger.warning(f"Không biên dịch được dense_dp C kernel ({exc}), dùng Python bytearray fallback.")
            return None
    try:
        lib = ctypes.CDLL(str(so_path))
        fn = lib.dense_dp
        fn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
        fn.restype = ctypes.c_int
        _DENSE_DP_KERNEL = fn
    except Exception as exc:
        logger.warning(f"Không nạp được dense_dp shared lib ({exc}), dùng Python bytearray fallback.")
        _DENSE_DP_KERNEL = None
    return _DENSE_DP_KERNEL


class BookAligner:
    def __init__(self, dict_lookup: Optional[DictionaryLookup] = None, method: str = "nlp"):
        self.dict_lookup = dict_lookup or DictionaryLookup()
        self.dp_aligner = PhoneticDPAligner(self.dict_lookup)
        self.cleaner = TextCleaner()
        self.method = method
        self.splitter = StatisticalSBDSplitter if method == "nlp" else RegexSentenceSplitter
        logger.info(f"Khởi tạo BookAligner với phương pháp: {self.method.upper()} (Splitter: {self.splitter.__name__})")

    @staticmethod
    def load_label_file(label_path: str) -> Dict[str, List[Dict[str, Any]]]:
        """Đọc file Label.txt (PPOCRLabel format) thành dictionary: {filename: [boxes]}."""
        pages = {}
        if not os.path.exists(label_path):
            return pages

        with open(label_path, "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line or "\t" not in line:
                    continue
                parts = line.split("\t", 1)
                img_path = parts[0]
                img_name = os.path.basename(img_path)
                try:
                    boxes = json.loads(parts[1])
                    pages[img_name] = boxes
                except Exception as e:
                    logger.warning(f"Lỗi parse JSON trong {label_path} dòng {img_name}: {e}")
        return pages

    @staticmethod
    def is_vi_header_or_footer(text: str, box: Optional[Dict[str, Any]] = None, min_body_y: Optional[float] = None) -> bool:
        """Nhận diện dòng số trang / tiêu đề đầu trang Quốc ngữ cần loại bỏ theo Quy định v2.4."""
        t = TextCleaner.normalize_nfc(text).strip()
        if not t:
            return True
        if _VI_NUM_HEADER_PATTERN.fullmatch(t) or _VI_HEADER_PATTERN.fullmatch(t):
            return True
        if TextCleaner().is_page_number_or_header(t):
            return True
        # Dòng đơn lẻ nằm hẳn trên vùng thân trang và có dạng header đánh số trang ("- ... - (...)")
        if box and min_body_y is not None:
            pts = box.get("points")
            if isinstance(pts, list) and len(pts) >= 4:
                y_max = max(p[1] for p in pts)
                if y_max < min_body_y - 120 and t.startswith("-") and ")" in t:
                    return True
        return False

    @classmethod
    def filter_body_boxes(cls, boxes: List[Dict[str, Any]], script_type: str = "ch") -> List[Dict[str, Any]]:
        """
        Loại bỏ các box rác ngoài khung nội dung chính (số trang, đường viền khung, gáy sách)
        theo Quy định v2.4 mà vẫn bảo toàn các cột/dòng ngắn hợp lệ bên trong khung.
        """
        if not boxes:
            return []

        if script_type == "vi":
            # Ước lượng đỉnh vùng thân trang từ các dòng văn bản thông thường (len >= 15)
            body_ys = []
            for b in boxes:
                txt = TextCleaner.normalize_nfc(str(b.get("transcription", ""))).strip()
                pts = b.get("points")
                if len(txt) >= 15 and isinstance(pts, list) and len(pts) >= 4 and not _VI_HEADER_PATTERN.fullmatch(txt):
                    body_ys.append(min(p[1] for p in pts))
            min_body_y = min(body_ys) if body_ys else None

            kept = []
            for b in boxes:
                txt = str(b.get("transcription", ""))
                if not cls.is_vi_header_or_footer(txt, b, min_body_y=min_body_y):
                    kept.append(b)
            return kept

        # script_type == "ch"
        # Thu thập hình học các cột thân trang tiêu chuẩn (độ dài >= 8 ký tự và có đủ 4 điểm)
        body_cols = []
        for b in boxes:
            txt = "".join(TextCleaner.normalize_nfc(str(b.get("transcription", ""))).split())
            pts = b.get("points")
            if len(txt) >= 8 and isinstance(pts, list) and len(pts) >= 4:
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                body_cols.append((min(xs), max(xs), min(ys), max(ys), max(xs) - min(xs)))

        # Nếu không có đủ hình học hoặc là dữ liệu ngắn / tổng hợp, giữ nguyên tất cả box không rỗng
        if not body_cols:
            return [b for b in boxes if TextCleaner.normalize_nfc(str(b.get("transcription", ""))).strip()]

        bx_min = min(c[0] for c in body_cols)
        bx_max = max(c[1] for c in body_cols)
        by_min = min(c[2] for c in body_cols)
        by_max = max(c[3] for c in body_cols)
        med_w = statistics.median(c[4] for c in body_cols) or 100.0

        kept = []
        for b in boxes:
            txt = "".join(TextCleaner.normalize_nfc(str(b.get("transcription", ""))).split())
            if not txt:
                continue
            pts = b.get("points")
            if not (isinstance(pts, list) and len(pts) >= 4):
                kept.append(b)
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            x1, x2 = min(xs), max(xs)
            y1, y2 = min(ys), max(ys)
            xc = (x1 + x2) * 0.5
            yc = (y1 + y2) * 0.5
            w = max(1.0, float(x2 - x1))
            h = max(1.0, float(y2 - y1))

            # Ngoài biên trái/phải của khung (chữ Nôm đọc phải->trái nên cột kết ngắn có thể nằm ngay bên trái bx_min)
            if xc < bx_min - med_w * 1.45 or xc > bx_max + med_w * 0.8:
                continue
            # Ngoài biên trên/dưới của khung
            if yc < by_min - med_w * 0.5 or yc > by_max + med_w * 0.5:
                continue
            # Đường kẻ khung mảnh bị OCR nhầm thành chữ (chiều rộng < 48% độ rộng cột chuẩn)
            if w < med_w * 0.48:
                continue
            # Ký tự đơn lẻ bị kéo giãn bất thường dọc theo đường viền (tỷ lệ cao/rộng > 3.5)
            if len(txt) == 1 and (h / w) > 3.5:
                continue
            kept.append(b)

        return kept

    def align_and_project_page(self, nom_page: str, vi_sents: List[str]) -> List[Tuple[str, str]]:
        """
        [NLP Method] Dóng hàng quy hoạch động cấp độ trang (Page-level DP Alignment)
        và chiếu ranh giới câu từ Quốc ngữ sang Hán Nôm để tránh hiện tượng trượt lệch (zero drift).
        """
        nom_clean = "".join(c for c in nom_page if not c.isspace())
        nom_tokens = [(m.group(), m.start(), m.end())
                      for m in re.finditer(r"\[MASK\]|.", nom_clean)]

        vi_full = " ".join(vi_sents)
        vi_tokens = []
        for match in re.finditer(r"[^\s.,!?:;\"'()\[\]]+", vi_full):
            syl = match.group()
            vi_tokens.append((syl, match.start(), match.end()))

        n = len(nom_tokens)
        m = len(vi_tokens)
        if n == 0 or m == 0:
            return [(nom_clean, vi_full)] if (nom_clean or vi_full) else []

        # Dense DP toàn ma trận (n+1) x (m+1) dùng mảng NumPy uint8 + kernel C gcc -O3
        uniq_n: Dict[str, int] = {}
        n_ids = np.empty(n, dtype=np.int32)
        for idx, (nc, _, _) in enumerate(nom_tokens):
            cid = uniq_n.get(nc)
            if cid is None:
                cid = len(uniq_n)
                uniq_n[nc] = cid
            n_ids[idx] = cid

        uniq_v: Dict[str, int] = {}
        v_ids = np.empty(m, dtype=np.int32)
        for idx, (vs, _, _) in enumerate(vi_tokens):
            vid = uniq_v.get(vs)
            if vid is None:
                vid = len(uniq_v)
                uniq_v[vs] = vid
            v_ids[idx] = vid

        uniq_cost = np.ones((len(uniq_n), len(uniq_v)), dtype=np.uint8)
        is_match = self.dict_lookup.is_phonetic_match
        for nc, cid in uniq_n.items():
            for vs, vid in uniq_v.items():
                if is_match(nc, vs):
                    uniq_cost[cid, vid] = 0

        cost_mat = np.ascontiguousarray(uniq_cost[n_ids[:, None], v_ids[None, :]])
        bt = np.zeros((n + 1, m + 1), dtype=np.uint8)

        kernel = _get_dense_dp_kernel()
        if kernel is not None:
            rc = kernel(n, m, cost_mat.ctypes.data, bt.ctypes.data)
            if rc != 0:
                raise MemoryError("dense_dp C kernel failed to allocate working rows")
        else:
            prev_row = list(range(m + 1))
            bt[0, 1:] = 3
            for i in range(1, n + 1):
                c_row = cost_mat[i - 1].tolist()
                b_row = bt[i]
                b_row[0] = 2
                curr_row = [i] + [0] * m
                for j in range(1, m + 1):
                    best = prev_row[j - 1] + c_row[j - 1]
                    op = 1
                    if prev_row[j] + 1 < best:
                        best = prev_row[j] + 1
                        op = 2
                    if curr_row[j - 1] + 1 < best:
                        best = curr_row[j - 1] + 1
                        op = 3
                    curr_row[j] = best
                    b_row[j] = op
                prev_row = curr_row

        # Traceback tìm ánh xạ từ vi token index sang nom token index
        vi_to_nom = {}
        curr_i, curr_j = n, m
        while curr_i > 0 or curr_j > 0:
            op = int(bt[curr_i, curr_j])
            if op == 1:
                curr_i -= 1
                curr_j -= 1
                vi_to_nom[curr_j] = curr_i
            elif op == 2:
                curr_i -= 1
            elif op == 3:
                curr_j -= 1
            else:
                break

        # Phân đoạn câu Nôm tương ứng từng câu Quốc ngữ
        results = []
        curr_vi_tok = 0
        last_nom_end = 0

        for s_idx, vi_s in enumerate(vi_sents):
            s_syls = len(re.findall(r"[^\s.,!?:;\"'()\[\]]+", vi_s))
            s_end_vi_tok = curr_vi_tok + s_syls

            mapped_noms = [vi_to_nom[t] for t in range(curr_vi_tok, min(s_end_vi_tok, m)) if t in vi_to_nom]
            # Các đoạn phải liên tiếp: giữ cả chữ bị DP đánh dấu deletion.
            # Câu cuối nhận phần còn lại kể cả khi không có token được ghép.
            if s_idx == len(vi_sents) - 1:
                n_end = n
            elif mapped_noms:
                n_end = max(last_nom_end, max(mapped_noms) + 1)
            else:
                n_end = last_nom_end
            start_char = nom_tokens[last_nom_end][1] if last_nom_end < n else len(nom_clean)
            end_char = nom_tokens[n_end - 1][2] if n_end else 0
            nom_s = nom_clean[start_char:end_char]
            last_nom_end = n_end

            curr_vi_tok = s_end_vi_tok
            results.append((nom_s, vi_s))

        return results

    _VI_SYL_RE = re.compile(r"[^\W\d_]+")

    def _fill_predicted_vi(self, raw_pairs: List[Tuple[str, str, Optional[str]]]) -> List[Tuple[str, str, str]]:
        """Âm dự đoán cho vế Nôm có vi=None (EBMT đơn giản): mỗi chữ lấy âm mà chính cuốn sách dóng với nó
        nhiều nhất ở các câu có số chữ Nôm bằng số âm tiết; chữ chưa gặp thì lấy một âm trong từ điển."""
        from collections import Counter, defaultdict
        seen: Dict[str, Counter] = defaultdict(Counter)
        for _, nom_s, vi_s in raw_pairs:
            if vi_s is None:
                continue
            chars = [c for c in nom_s if unicodedata.category(c) in ("Lo", "Co")]
            syls = self._VI_SYL_RE.findall(vi_s)
            if chars and len(chars) == len(syls):
                for c, syl in zip(chars, syls):
                    seen[c][syl.lower()] += 1

        def read(c: str) -> str:
            if seen.get(c):
                return seen[c].most_common(1)[0][0]
            readings = sorted(self.dict_lookup.get_readings(c))
            return readings[0] if readings else "〓"

        out = []
        for img, nom_s, vi_s in raw_pairs:
            if vi_s is None:
                syls = [read(c) for c in nom_s if unicodedata.category(c) in ("Lo", "Co")]
                vi_s = " ".join(syls)
                vi_s = vi_s.upper() if self._NOM_HEADING_RE.fullmatch(nom_s) else vi_s[:1].upper() + vi_s[1:]
            out.append((img, nom_s, vi_s))
        return out

    @staticmethod
    def _coalesce_pairs(raw_pairs: List[Tuple[str, str, str]]) -> List[Tuple[str, str, str]]:
        """
        Gộp các đoạn chỉ có một vế vào hàng liền kề để đảm bảo không có hàng nào
        bị rỗng ch_txt hoặc vi_txt (tuân thủ Quy định v2.4) mà vẫn giữ nguyên toàn bộ ký tự.
        """
        coalesced: List[List[str]] = []
        pending_nom_img: Optional[str] = None
        pending_nom = ""
        pending_vi = ""

        for ch_img, nom_s, vi_s in raw_pairs:
            nom_clean = nom_s.strip()
            vi_clean = vi_s.strip()
            if not nom_clean and not vi_clean:
                continue

            if nom_clean and vi_clean:
                if pending_nom:
                    ch_img = pending_nom_img or ch_img
                    nom_clean = pending_nom + nom_clean
                    pending_nom = ""
                    pending_nom_img = None
                if pending_vi:
                    vi_clean = f"{pending_vi} {vi_clean}".strip()
                    pending_vi = ""
                coalesced.append([ch_img, nom_clean, vi_clean])
            elif nom_clean and not vi_clean:
                if coalesced:
                    coalesced[-1][1] += nom_clean
                else:
                    if not pending_nom:
                        pending_nom_img = ch_img
                    pending_nom += nom_clean
            else:  # vi_clean and not nom_clean
                if coalesced:
                    coalesced[-1][2] = f"{coalesced[-1][2]} {vi_clean}".strip()
                else:
                    pending_vi = f"{pending_vi} {vi_clean}".strip()

        return [(item[0], item[1], item[2]) for item in coalesced]

    @staticmethod
    def _write_clean_labels(
        clean_dir: Path,
        ch_clean_pages: Dict[str, List[Dict[str, Any]]],
        vi_clean_pages: Dict[str, List[Dict[str, Any]]],
        filter_fn=None,
    ) -> Dict[str, str]:
        """Xuất bản sao sạch Label.txt, Label_char.txt và fileState.txt phục vụ check-diff SYNC."""
        ch_dir = clean_dir / "ch"
        vi_dir = clean_dir / "vi"
        ch_dir.mkdir(parents=True, exist_ok=True)
        vi_dir.mkdir(parents=True, exist_ok=True)

        ch_lines, ch_states, char_lines, char_states = [], [], [], []
        for img_name in sorted(ch_clean_pages.keys()):
            boxes = PPOCRAdapter.sort_boxes_reading_order(ch_clean_pages[img_name], script_type="ch")
            ch_lines.append(
                PPOCRAdapter.format_label_entry("ch", img_name, boxes, script_type="ch", preserve_order=True)
            )
            st = PPOCRAdapter.format_state_entry("ch", img_name)
            ch_states.append(st)

            char_boxes = PPOCRAdapter.split_boxes_to_chars(boxes)
            char_lines.append(
                PPOCRAdapter.format_label_entry("ch", img_name, char_boxes, script_type="ch", preserve_order=True)
            )
            char_states.append(st)

        vi_lines, vi_states = [], []
        for img_name in sorted(vi_clean_pages.keys()):
            boxes = vi_clean_pages[img_name]
            vi_lines.append(
                PPOCRAdapter.format_label_entry("vi", img_name, boxes, script_type="vi", preserve_order=True)
            )
            vi_states.append(PPOCRAdapter.format_state_entry("vi", img_name))

        (ch_dir / "Label.txt").write_text("".join(ch_lines), encoding="utf-8")
        (ch_dir / "fileState.txt").write_text("".join(ch_states), encoding="utf-8")
        (ch_dir / "Label_char.txt").write_text("".join(char_lines), encoding="utf-8")
        (ch_dir / "fileState_char.txt").write_text("".join(char_states), encoding="utf-8")
        (vi_dir / "Label.txt").write_text("".join(vi_lines), encoding="utf-8")
        (vi_dir / "fileState.txt").write_text("".join(vi_states), encoding="utf-8")

        return {
            "ch_label": str(ch_dir / "Label.txt"),
            "ch_char_label": str(ch_dir / "Label_char.txt"),
            "vi_label": str(vi_dir / "Label.txt"),
        }

    _NOM_HEADING_RE = re.compile(r"(調次[壹没𠄩𠀧𦊚𠄼𦒹𬙞參𠔭𠃩𨑮𠄻廿卄卅]+)")

    @staticmethod
    def _is_vi_heading(line: str) -> bool:
        """Dòng tiêu đề in hoa toàn bộ ('SÁCH DẠY ĐẤNG LÀM NGƯỜI SỬA MÌNH', 'ĐIỀU THỨ NHẤT')."""
        letters = [c for c in line if c.isalpha()]
        return len(letters) >= 4 and all(c.isupper() for c in letters)

    def _split_vi_lines(self, vi_lines: List[str]) -> List[str]:
        """Tách câu Quốc ngữ, coi mỗi tiêu đề in hoa là một câu riêng như bản Quốc ngữ.

        Tiêu đề không có dấu chấm nên bộ tách câu sẽ gộp nó vào câu sau. Ở đây cắt văn bản
        tại các dòng tiêu đề: dòng 'ĐIỀU THỨ ...' luôn đứng riêng, các dòng in hoa liền nhau
        khác (tên sách xuống dòng 'SÁCH DẠY' / 'ĐẤNG LÀM NGƯỜI SỬA MÌNH') gộp thành một câu.
        """
        def body(lines: List[str]) -> List[str]:
            if not lines:
                return []
            text = self.cleaner.clean_spaces(self.cleaner.fix_line_break_hyphens("\n".join(lines)))
            return self.splitter.split_quoc_ngu(text)

        sents: List[str] = []
        buf: List[str] = []
        heading: List[str] = []
        for ln in vi_lines:
            if self._is_vi_heading(ln):
                sents.extend(body(buf))
                buf = []
                if ln.startswith("ĐIỀU THỨ"):
                    if heading:
                        sents.append(" ".join(heading))
                    sents.append(ln)
                    heading = []
                else:
                    heading.append(ln)
                continue
            if heading:
                sents.append(" ".join(heading))
                heading = []
            buf.append(ln)
        if heading:
            sents.append(" ".join(heading))
        sents.extend(body(buf))
        return sents

    _VI_TOC_NUM_RE = re.compile(r"^\d+\s*[-–]")
    _CH_TOC_NUM_RE = re.compile(r"^[一二三四五六七八九十百卄廿卅]{1,3}$")
    _CH_TOC_PAGE_RE = re.compile(r"^(?:第.{1,3}張|[一二三四五六七八九十百卄廿卅]{1,6})$")

    @classmethod
    def _is_front_or_toc_pair(cls, ch_boxes: List[Dict[str, Any]], vi_boxes: List[Dict[str, Any]]) -> bool:
        """Nhận diện trang bìa, trang bản quyền hoặc trang Mục lục để giữ ranh giới trang và tách từng mục 1-1."""
        if not ch_boxes or not vi_boxes:
            return False
        vi_lines = [" ".join(PPOCRAdapter.clean_transcription(b.get("transcription", "")).split()) for b in vi_boxes]
        vi_lines = [ln for ln in vi_lines if ln]
        joined_vi = " ".join(vi_lines)
        ch_texts = [PPOCRAdapter.clean_transcription(b.get("transcription", "")) for b in ch_boxes]
        if any(s in joined_vi for s in ("MỤC LỤC", "Mục Lục Chung")):
            return True
        if len(vi_lines) <= 6 and (
            ("Giám Mục" in joined_vi and "Thiên Chúa" in joined_vi)
            or ("SÁCH DẠY" in joined_vi and "ĐIỀU THỨ" not in joined_vi and len(ch_texts) <= 2)
        ):
            return True
        return sum(1 for ln in vi_lines if cls._VI_TOC_NUM_RE.match(ln)) >= 3

    @classmethod
    def _pair_front_or_toc_entries(
        cls,
        ch_boxes: List[Dict[str, Any]],
        vi_boxes: List[Dict[str, Any]],
    ) -> Optional[List[Tuple[str, str]]]:
        """Ghép 1-1 các dòng bìa/bản quyền hoặc từng mục Mục lục (gồm số mục, tiêu đề, số trang)."""
        vi_lines = [" ".join(PPOCRAdapter.clean_transcription(b.get("transcription", "")).split()) for b in vi_boxes]
        vi_lines = [ln for ln in vi_lines if ln]
        ch_lines = ["".join(PPOCRAdapter.clean_transcription(b.get("transcription", "")).split()) for b in ch_boxes]
        ch_lines = [ln for ln in ch_lines if ln]
        if not vi_lines or not ch_lines:
            return None

        joined_vi = " ".join(vi_lines)
        # Trang bìa (ví dụ 011 <-> 624)
        if len(ch_lines) == 1 and "SÁCH DẠY" in joined_vi and not any(cls._VI_TOC_NUM_RE.match(ln) for ln in vi_lines):
            return [(ch_lines[0], joined_vi)]
        # Trang bản quyền / năm in (ví dụ 012 <-> 623)
        if len(ch_lines) == 2 and "Giám Mục" in joined_vi:
            year_vi = " ".join(ln for ln in vi_lines if "Giám Mục" not in ln)
            pub_vi = " ".join(ln for ln in vi_lines if "Giám Mục" in ln)
            if year_vi and pub_vi:
                return [(ch_lines[0], year_vi), (ch_lines[1], pub_vi)]

        # Trang Mục lục: phân nhóm theo từng mục Quốc ngữ và từng cột Hán Nôm
        vi_entries: List[str] = []
        curr_vi: List[str] = []
        for ln in vi_lines:
            if ln in ("MỤC LỤC", "Mục Lục Chung") or ln.startswith("SÁCH DẠY ĐẤNG LÀM"):
                if curr_vi:
                    vi_entries.append(" ".join(curr_vi))
                    curr_vi = []
                vi_entries.append(ln)
            elif cls._VI_TOC_NUM_RE.match(ln):
                if curr_vi:
                    vi_entries.append(" ".join(curr_vi))
                curr_vi = [ln]
            else:
                curr_vi.append(ln)
        if curr_vi:
            vi_entries.append(" ".join(curr_vi))

        ch_entries: List[str] = []
        i = 0
        while i < len(ch_lines):
            tok = ch_lines[i]
            if tok in ("目錄", "目錄終") or tok.startswith("𱏺𠰺等濫"):
                ch_entries.append(tok)
                i += 1
            elif cls._CH_TOC_NUM_RE.fullmatch(tok) and i + 1 < len(ch_lines):
                parts = [tok, ch_lines[i + 1]]
                i += 2
                if i < len(ch_lines) and cls._CH_TOC_PAGE_RE.fullmatch(ch_lines[i]):
                    parts.append(ch_lines[i])
                    i += 1
                ch_entries.append("".join(parts))
            else:
                ch_entries.append(tok)
                i += 1

        if len(ch_entries) == len(vi_entries) and ch_entries:
            return list(zip(ch_entries, vi_entries))
        return None

    def project_book_pairs(
        self,
        book_dir: str,
        book_name: str,
        clean_labels_dir: Optional[str] = None,
        preserve_curated_labels: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Đọc Label.txt, (tùy chọn lọc box rác ngoài khung nếu không giữ nguyên nhãn đã hiệu đính),
        nối câu xuyên trang (ngoại trừ trang bìa/mục lục) và chiếu ranh giới câu DP
        để tạo danh sách cặp câu sạch `[{"img_id", "sentence_id", "ch_txt", "vi_txt"}]`.
        """
        ch_label_path = os.path.join(book_dir, "ch", "Label.txt")
        vi_label_path = os.path.join(book_dir, "vi", "Label.txt")
        image_map_path = os.path.join(book_dir, f"{book_name}_image_map.json")

        if not os.path.exists(ch_label_path):
            raise FileNotFoundError(f"Không tìm thấy file {ch_label_path}")
        if not os.path.exists(vi_label_path):
            raise FileNotFoundError(f"Không tìm thấy file {vi_label_path}")

        raw_ch_pages = self.load_label_file(ch_label_path)
        raw_vi_pages = self.load_label_file(vi_label_path)

        if preserve_curated_labels is None:
            preserve_curated_labels = clean_labels_dir is None

        if preserve_curated_labels:
            ch_pages_data = raw_ch_pages
            vi_pages_data = raw_vi_pages
        else:
            ch_pages_data = {
                img: PPOCRAdapter.sort_boxes_reading_order(self.filter_body_boxes(boxes, "ch"), script_type="ch")
                for img, boxes in raw_ch_pages.items()
            }
            vi_pages_data = {
                img: self.filter_body_boxes(boxes, "vi")
                for img, boxes in raw_vi_pages.items()
            }

        clean_paths = {}
        if clean_labels_dir:
            clean_paths = self._write_clean_labels(Path(clean_labels_dir), ch_pages_data, vi_pages_data)

        page_pairs = []
        if os.path.exists(image_map_path):
            try:
                with open(image_map_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    page_pairs = data.get("pairs", [])
            except Exception as e:
                logger.warning(f"Không đọc được {image_map_path}: {e}")

        raw_sentence_pairs: List[Tuple[str, str, Optional[str]]] = []
        predicted_imgs: set = set()

        if page_pairs:
            logger.info(f"Dóng hàng theo {len(page_pairs)} cặp trang từ {image_map_path}...")
            stitched_pairs = []
            pending: Dict[str, List[str]] = {"ch": [], "vi": []}
            for pair in page_pairs:
                if not pair.get("ch") or not pair.get("vi"):
                    if pending["ch"]:
                        stitched_pairs.append(pending)
                        pending = {"ch": [], "vi": []}
                    stitched_pairs.append(pair)
                    continue
                if (
                    len(pair["ch"]) == 1
                    and len(pair["vi"]) == 1
                    and self._is_front_or_toc_pair(
                        ch_pages_data.get(pair["ch"][0], []),
                        vi_pages_data.get(pair["vi"][0], []),
                    )
                ):
                    if pending["ch"]:
                        stitched_pairs.append(pending)
                        pending = {"ch": [], "vi": []}
                    stitched_pairs.append({**pair, "_structured_toc": True})
                    continue
                pending["ch"].extend(pair["ch"])
                pending["vi"].extend(pair["vi"])
                tail = " ".join(
                    PPOCRAdapter.clean_transcription(b.get("transcription", ""))
                    for b in vi_pages_data.get(pair["vi"][-1], [])
                ).rstrip().rstrip('\"\'”»）)」』').rstrip()
                if tail and tail[-1] in PageStitcher.VI_TERMINAL_PUNCT:
                    stitched_pairs.append(pending)
                    pending = {"ch": [], "vi": []}
            if pending["ch"]:
                stitched_pairs.append(pending)

            for pair in stitched_pairs:
                ch_imgs = pair.get("ch", [])
                vi_imgs = pair.get("vi", [])
                if ch_imgs and not vi_imgs:
                    for image in ch_imgs:
                        page_text = TextCleaner.normalize_nfc("".join(
                            PPOCRAdapter.clean_transcription(b.get("transcription", ""))
                            for b in ch_pages_data.get(image, [])
                        ))
                        # tiêu đề 'ĐIỀU THỨ ...' (調次...) là một câu riêng như bản Quốc ngữ
                        for piece in self._NOM_HEADING_RE.split(page_text):
                            if piece.strip():
                                raw_sentence_pairs.append((image, piece, None))
                                predicted_imgs.add(image)
                    continue
                if not ch_imgs or not vi_imgs:
                    continue

                if pair.get("_structured_toc") and len(ch_imgs) == 1 and len(vi_imgs) == 1:
                    struct_pairs = self._pair_front_or_toc_entries(
                        ch_pages_data.get(ch_imgs[0], []),
                        vi_pages_data.get(vi_imgs[0], []),
                    )
                    if struct_pairs:
                        for nom_s, vi_s in struct_pairs:
                            raw_sentence_pairs.append((ch_imgs[0], TextCleaner.normalize_nfc(nom_s), TextCleaner.normalize_nfc(vi_s)))
                        continue

                ch_parts = []
                ch_spans = []
                ch_offset = 0
                for image in ch_imgs:
                    page_text = TextCleaner.normalize_nfc("".join(
                        PPOCRAdapter.clean_transcription(b.get("transcription", ""))
                        for b in ch_pages_data.get(image, [])
                    ))
                    ch_parts.append(page_text)
                    page_length = sum(not c.isspace() for c in page_text)
                    ch_spans.append((ch_offset, ch_offset + page_length, image))
                    ch_offset += page_length
                ch_text = "".join(ch_parts)

                vi_raw_lines = []
                for image in vi_imgs:
                    for b in vi_pages_data.get(image, []):
                        line_txt = " ".join(PPOCRAdapter.clean_transcription(b.get("transcription", "")).split())
                        if line_txt:
                            vi_raw_lines.append(line_txt)
                vi_text = self.cleaner.clean_spaces(self.cleaner.fix_line_break_hyphens("\n".join(vi_raw_lines)))

                if not ch_text and not vi_text:
                    continue

                vi_sents = self._split_vi_lines(vi_raw_lines)
                if self.method == "nlp" and vi_sents:
                    sentence_pairs = self.align_and_project_page(ch_text, vi_sents)
                else:
                    ch_sents = self.splitter.split_han_nom(ch_text)
                    max_s = max(len(ch_sents), len(vi_sents))
                    sentence_pairs = [
                        (ch_sents[i] if i < len(ch_sents) else "", vi_sents[i] if i < len(vi_sents) else "")
                        for i in range(max_s)
                    ]

                nom_offset = 0
                for nom_s, vi_s in sentence_pairs:
                    ch_img = next(
                        (image for start, end, image in ch_spans if start <= nom_offset < end),
                        ch_imgs[-1],
                    )
                    nom_offset += sum(not c.isspace() for c in nom_s)
                    raw_sentence_pairs.append((ch_img, TextCleaner.normalize_nfc(nom_s), TextCleaner.normalize_nfc(vi_s)))
        else:
            ch_images = sorted(ch_pages_data.keys(), reverse=True)
            vi_images = sorted(vi_pages_data.keys())

            ch_page_list = [
                {"img_id": img, "text": "".join(PPOCRAdapter.clean_transcription(b.get("transcription", "")) for b in ch_pages_data[img])}
                for img in ch_images
            ]
            vi_page_list = [
                {"img_id": img, "text": "\n".join(PPOCRAdapter.clean_transcription(b.get("transcription", "")) for b in vi_pages_data[img])}
                for img in vi_images
            ]

            nom_sentences = PageStitcher.stitch_and_split_pages(ch_page_list, script="ch", cleaner=self.cleaner, splitter=self.splitter)
            vi_sentences = PageStitcher.stitch_and_split_pages(vi_page_list, script="vi", cleaner=self.cleaner, splitter=self.splitter)

            max_len = max(len(nom_sentences), len(vi_sentences))
            for idx in range(max_len):
                nom_item = nom_sentences[idx] if idx < len(nom_sentences) else None
                vi_item = vi_sentences[idx] if idx < len(vi_sentences) else None
                ch_img = nom_item["img_id"] if nom_item else (ch_images[0] if ch_images else "")
                nom_s = nom_item["text"] if nom_item else ""
                vi_s = vi_item["text"] if vi_item else ""
                raw_sentence_pairs.append((ch_img, TextCleaner.normalize_nfc(nom_s), TextCleaner.normalize_nfc(vi_s)))

        if predicted_imgs:
            raw_sentence_pairs = self._fill_predicted_vi(raw_sentence_pairs)

        # Đảm bảo không có hàng nào rỗng một vế trước khi đánh sentence_id
        coalesced = self._coalesce_pairs(raw_sentence_pairs)
        pairs_out = []
        page_sentence_counters: Dict[str, int] = {}
        for ch_img, nom_s, vi_s in coalesced:
            page_sentence_counters[ch_img] = page_sentence_counters.get(ch_img, 0) + 1
            s_i = page_sentence_counters[ch_img]
            base_ch_id = ch_img.replace(".jpg", "").replace(".png", "")
            pairs_out.append({
                "img_id": ch_img,
                "sentence_id": f"{base_ch_id}.{s_i}",
                "ch_txt": nom_s,
                "vi_txt": vi_s,
            })

        return {
            "pairs": pairs_out,
            "clean_paths": clean_paths,
            "predicted_imgs": sorted(predicted_imgs),
        }

    def align_book(
        self,
        book_dir: str,
        book_name: str,
        output_dir: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Thực hiện toàn bộ quy trình dóng hàng cho một cuốn sách:
        1. Đọc Label.txt của ch/ và vi/
        2. Ghép cặp trang theo image_map.json (nếu có)
        3. Dóng hàng DP và xuất file .csv (UTF-8 BOM), .xlsx (tô 3 màu chuẩn v2.4)
        4. Đánh giá và trả về metrics
        """
        output_dir = output_dir or book_dir
        projected = self.project_book_pairs(book_dir=book_dir, book_name=book_name)

        aligned_rows = []
        for p in projected["pairs"]:
            res = self.dp_aligner.align_sentence(p["ch_txt"], p["vi_txt"])
            aligned_rows.append({
                "img_id": p["img_id"],
                "sentence_id": p["sentence_id"],
                "ch_txt": res["ch_txt"],
                "vi_txt": res["vi_txt"],
                "text_diff": res["text_diff"],
            })

        # Xuất file kết quả
        csv_out = os.path.join(output_dir, f"{book_name}.csv")
        xlsx_out = os.path.join(output_dir, f"{book_name}.xlsx")

        logger.info(f"Đang xuất file CSV: {csv_out}")
        AlignmentExporter.export_csv(aligned_rows, csv_out)

        logger.info(f"Đang xuất file Excel tô màu: {xlsx_out}")
        AlignmentExporter.export_xlsx(aligned_rows, xlsx_out)

        # Đánh giá metrics
        metrics = AlignmentExporter.evaluate_dataset(aligned_rows)
        logger.info(f"Kết quả đánh giá sách '{book_name}':")
        logger.info(f"  - Tổng số hàng: {metrics['total_rows']}")
        logger.info(f"  - Số hàng dịch âm 1-1: {metrics['transliterated_rows']}")
        logger.info(f"  - Số hàng null: {metrics['null_rows']} ({metrics['null_ratio_percent']}%)")
        logger.info(f"  - Tổng số chữ Nôm tính điểm: {metrics['total_scored_nom_chars']}")
        logger.info(f"  - Số chữ không tương đồng (đỏ): {metrics['unmatched_error_chars']}")
        logger.info(f"  - Tỷ lệ chữ vàng (warn): {metrics['yellow_ratio_percent']}%")
        logger.info(f"  - ĐỘ TƯƠNG ĐỒNG: {metrics['similarity_percent']}% (Đạt: {metrics['is_passing']})")

        return {
            "metrics": metrics,
            "csv_path": csv_out,
            "xlsx_path": xlsx_out,
            "aligned_rows_count": len(aligned_rows)
        }
