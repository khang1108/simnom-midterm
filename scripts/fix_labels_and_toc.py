"""Fix Tập 1 front-matter/TOC boxes, missing chapter headings, border hallucinations, and verified VI OCR typos."""

from __future__ import annotations

import copy
import cv2
import json
import numpy as np
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "tools" / "ocr-nom-align" / "src"))

from src.aligner.book_aligner import BookAligner
from src.ocr.ppocr_adapter import PPOCRAdapter
from ocr_nom_align.lev import edit_script
from ocr_nom_align.readings import ReadingTable
from ocr_nom_align.tokens import nom_tokens, syllable_key, vi_tokens

T1_DIR = ROOT_DIR / "data" / "processed" / "T1_Sách Dạy Đấng Làm Người Sửa Mình (Tập 1)"
T2_DIR = ROOT_DIR / "data" / "processed" / "T1_Sách Dạy Đấng Làm Người Sửa Mình (Tập 2)"
BACKUP_DIR = Path("/home/phuckhang/.gemini/antigravity/brain/a8dd6af9-6a1d-4c96-baea-0c2642dffefe/scratch/backup_labels")

ORNAMENT_TOKENS = ("嘉嘉", "臺臺", "竟竟", "不不不", "秋冬冬", "亳臺臨", "王臺", "嘉熙", "臺色")
NOTE_MARK_RE = re.compile(r"\s*(?:\(\d+\)|\[\d+\])")


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def pts4(x1: int, y1: int, x2: int, y2: int) -> List[List[int]]:
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


def tight_box(gray: np.ndarray, roi: Tuple[int, int, int, int], pad: int = 4) -> List[List[int]]:
    x1, y1, x2, y2 = roi
    h, w = gray.shape[:2]
    x1c, y1c = max(0, x1), max(0, y1)
    x2c, y2c = min(w, x2), min(h, y2)
    sub = 255 - gray[y1c:y2c, x1c:x2c]
    ys, xs = np.where(sub > 40)
    if len(xs) == 0:
        return pts4(x1c, y1c, x2c, y2c)
    return pts4(
        max(0, x1c + int(xs.min()) - pad),
        max(0, y1c + int(ys.min()) - pad),
        min(w, x1c + int(xs.max()) + pad),
        min(h, y1c + int(ys.max()) + pad),
    )


def box_rect(bx: Dict[str, Any]) -> Tuple[int, int, int, int]:
    pts = bx["points"]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def load_label(path: Path) -> Tuple[List[str], Dict[str, Tuple[str, List[Dict[str, Any]]]]]:
    order: List[str] = []
    entries: Dict[str, Tuple[str, List[Dict[str, Any]]]] = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip() or "\t" not in line:
            continue
        rel, js = line.split("\t", 1)
        img = rel.replace("\\", "/").rsplit("/", 1)[-1]
        order.append(img)
        entries[img] = (rel, json.loads(js))
    return order, entries


def save_label_from_entries(
    path: Path,
    order: List[str],
    entries: Dict[str, Tuple[str, List[Dict[str, Any]]]],
    folder_name: str,
    state_path: Path | None = None,
) -> None:
    lines: List[str] = []
    states: List[str] = []
    for img in order:
        rel, boxes = entries[img]
        norm_boxes = []
        for b in boxes:
            nb = {
                "transcription": PPOCRAdapter.clean_transcription(b.get("transcription", "")),
                "points": PPOCRAdapter.ensure_4_points(b.get("points", [])),
            }
            if "difficult" in b:
                nb["difficult"] = bool(b["difficult"])
            norm_boxes.append(nb)
        lines.append(f"{rel}\t{json.dumps(norm_boxes, ensure_ascii=False)}\n")
        states.append(PPOCRAdapter.format_state_entry(folder_name, img))
    path.write_text("".join(lines), encoding="utf-8")
    if state_path is not None:
        state_path.write_text("".join(states), encoding="utf-8")


def build_toc_boxes_t1(ch_entries: Dict[str, Any], vi_entries: Dict[str, Any]) -> None:
    pfx = "T1_Sách Dạy Đấng Làm Người Sửa Mình (Tập 1)"
    ch_dir = T1_DIR / "ch"
    vi_dir = T1_DIR / "vi"

    # 1. Cover 624 <-> 011, Imprimatur 623 <-> 012
    fn624 = f"{pfx}.624.jpg"
    ch_entries[fn624][1][:] = [ch_entries[fn624][1][0]]
    fn011 = f"{pfx}.011.jpg"
    for b in vi_entries[fn011][1]:
        b["transcription"] = b["transcription"].replace("ĐẮNG", "ĐẤNG")
    fn012 = f"{pfx}.012.jpg"
    for b in vi_entries[fn012][1]:
        b["transcription"] = b["transcription"].replace("Bông Truyền Tử", "Đông Truyền Tử")

    # 2. CH 622.jpg (Items 1..7)
    fn622 = f"{pfx}.622.jpg"
    g622 = cv2.imread(str(ch_dir / fn622), cv2.IMREAD_GRAYSCALE)
    old622 = ch_entries[fn622][1]
    assert len(old622) == 7
    p622_rois = [
        ("第一張", (585, 1155, 642, 1280)),
        ("十四", (522, 1155, 582, 1245)),
        ("卄六", (468, 1140, 526, 1245)),
        ("卅九", (424, 1155, 470, 1245)),
        ("五十一", (368, 1155, 415, 1268)),
        ("六十六", (312, 1125, 370, 1278)),
        ("七十九", (255, 1125, 315, 1280)),
    ]
    num622_rois = [
        ("一", (592, 225, 636, 305)),
        ("二", (532, 225, 578, 305)),
        ("三", (476, 225, 524, 305)),
        ("四", (424, 225, 470, 305)),
        ("五", (368, 225, 415, 305)),
        ("六", (312, 225, 362, 305)),
        ("七", (255, 225, 306, 305)),
    ]
    new622 = [
        {"transcription": "𱏺𠰺等濫𠊚所命", "points": tight_box(g622, (698, 440, 782, 955))},
        {"transcription": "目錄", "points": tight_box(g622, (635, 640, 695, 775))},
    ]
    for i in range(7):
        new622.append({"transcription": num622_rois[i][0], "points": tight_box(g622, num622_rois[i][1])})
        new622.append(copy.deepcopy(old622[i]))
        new622.append({"transcription": p622_rois[i][0], "points": tight_box(g622, p622_rois[i][1])})
    ch_entries[fn622][1][:] = new622

    # VI 013.jpg (Items 1..7)
    fn013 = f"{pfx}.013.jpg"
    g013 = cv2.imread(str(vi_dir / fn013), cv2.IMREAD_GRAYSCALE)
    old013 = vi_entries[fn013][1]
    assert len(old013) == 19
    new013 = [
        copy.deepcopy(old013[0]),
        copy.deepcopy(old013[1]),
        # Item 1
        {"transcription": "1 -", "points": tight_box(g013, (145, 492, 228, 535))},
        copy.deepcopy(old013[2]), copy.deepcopy(old013[3]), copy.deepcopy(old013[4]),
        # Item 2
        {"transcription": "2 -", "points": tight_box(g013, (145, 598, 228, 642))},
        copy.deepcopy(old013[5]), copy.deepcopy(old013[6]), copy.deepcopy(old013[7]),
        {"transcription": "14", "points": tight_box(g013, (825, 675, 888, 720))},
        # Item 3
        {"transcription": "3 -", "points": tight_box(g013, (145, 742, 228, 788))},
        copy.deepcopy(old013[8]), copy.deepcopy(old013[9]), copy.deepcopy(old013[10]),
        {"transcription": "26", "points": tight_box(g013, (825, 822, 888, 868))},
        # Item 4
        {"transcription": "4 -", "points": tight_box(g013, (145, 892, 228, 935))},
        copy.deepcopy(old013[11]), copy.deepcopy(old013[12]),
        {"transcription": "39", "points": tight_box(g013, (825, 926, 888, 970))},
        # Item 5
        {"transcription": "5 -", "points": tight_box(g013, (145, 996, 228, 1042))},
        copy.deepcopy(old013[13]), copy.deepcopy(old013[14]),
        {"transcription": "51", "points": tight_box(g013, (825, 1032, 888, 1076))},
        # Item 6
        {"transcription": "6 -", "points": tight_box(g013, (145, 1104, 228, 1148))},
        copy.deepcopy(old013[15]), copy.deepcopy(old013[16]),
        {"transcription": "66", "points": tight_box(g013, (825, 1140, 888, 1184))},
        # Item 7
        {"transcription": "7 -", "points": tight_box(g013, (145, 1210, 228, 1254))},
        copy.deepcopy(old013[17]), copy.deepcopy(old013[18]),
        {"transcription": "79", "points": tight_box(g013, (825, 1245, 888, 1290))},
    ]
    vi_entries[fn013][1][:] = new013

    # 3. CH 621.jpg (Items 8..17) & VI 014.jpg
    fn621 = f"{pfx}.621.jpg"
    g621 = cv2.imread(str(ch_dir / fn621), cv2.IMREAD_GRAYSCALE)
    old621 = ch_entries[fn621][1]
    assert len(old621) == 19
    # Fix 買->實 in Item 13 (old621[11])
    old621[11]["transcription"] = old621[11]["transcription"].replace("買", "實")
    # Split old621[16] ("十六𠰺𧗱事篤𢚸除") cleanly
    b16 = old621[16]
    x1_16, _, x2_16, _ = box_rect(b16)
    col_chunks_621 = [
        ([old621[0], old621[1]], "九十一", (712, 1108, 762, 1220)),
        ([old621[2], old621[3]], "一百二", (658, 1122, 708, 1225)),
        ([old621[4], old621[5]], "一百卄四", (606, 1125, 654, 1265)),
        ([old621[6], old621[7]], "一百四十六", (550, 1125, 598, 1298)),
        ([old621[8], old621[9]], "一百六十一", (496, 1125, 544, 1290)),
        ([old621[10], old621[11]], "一百八十五", (442, 1125, 498, 1298)),
        ([old621[12], old621[13]], "二百六", (392, 1125, 435, 1235)),
        ([old621[14], old621[15]], "二百十七", (332, 1125, 378, 1270)),
        ([
            {"transcription": "十六", "points": tight_box(g621, (x1_16 - 4, 232, x2_16 + 4, 332))},
            {"transcription": "𠰺𧗱事篤𢚸除", "points": tight_box(g621, (x1_16 - 4, 336, x2_16 + 4, 585))},
        ], "二百卄七", (276, 1122, 334, 1270)),
        ([old621[17], old621[18]], "二百卅八", (222, 1122, 272, 1272)),
    ]
    new621 = []
    for boxes_col, pg_txt, pg_roi in col_chunks_621:
        new621.extend(copy.deepcopy(boxes_col))
        new621.append({"transcription": pg_txt, "points": tight_box(g621, pg_roi)})
    ch_entries[fn621][1][:] = new621

    fn014 = f"{pfx}.014.jpg"
    g014 = cv2.imread(str(vi_dir / fn014), cv2.IMREAD_GRAYSCALE)
    old014 = vi_entries[fn014][1]
    assert len(old014) == 17
    old014[16]["transcription"] = old014[16]["transcription"].replace("chữa thật", "chừa thật")
    new014 = (
        copy.deepcopy(old014[:14])
        + [{"transcription": "217", "points": tight_box(g014, (790, 1042, 862, 1084))}]
        + copy.deepcopy(old014[14:])
        + [{"transcription": "238", "points": tight_box(g014, (790, 1242, 862, 1284))}]
    )
    vi_entries[fn014][1][:] = new014

    # 4. CH 620.jpg (Items 18..27) & VI 015.jpg
    fn620 = f"{pfx}.620.jpg"
    g620 = cv2.imread(str(ch_dir / fn620), cv2.IMREAD_GRAYSCALE)
    old620 = ch_entries[fn620][1]
    assert len(old620) == 12
    # Item 18 (Col 1), 19 (0,1), 20 (2,3), 21 (4,5), 22 (6), 23 (7,8), 24 (9), 25 (10,11), 26, 27
    new620 = [
        # Item 18 (restored Col 1)
        {"transcription": "十八", "points": tight_box(g620, (758, 232, 808, 326))},
        {"transcription": "講𧗱事稱罪", "points": tight_box(g620, (758, 340, 808, 545))},
        {"transcription": "二百五十九", "points": tight_box(g620, (760, 1110, 812, 1295))},
        # Item 19
        copy.deepcopy(old620[0]), copy.deepcopy(old620[1]),
        {"transcription": "二百七十三", "points": tight_box(g620, (694, 1108, 756, 1298))},
        # Item 20
        {"transcription": "卄", "points": tight_box(g620, (648, 225, 702, 298))},
        copy.deepcopy(old620[3]),
        {"transcription": "二百八十八", "points": tight_box(g620, (640, 1108, 700, 1298))},
        # Item 21
        {"transcription": "卄一", "points": tight_box(g620, (592, 225, 644, 324))},
        copy.deepcopy(old620[5]),
        {"transcription": "二百九十九", "points": tight_box(g620, (585, 1108, 645, 1298))},
        # Item 22
        {"transcription": "卄二", "points": tight_box(g620, (540, 225, 588, 330))},
        {"transcription": "講𧗱几奇𢚸𠹾禮欺群默罪重云云", "points": tight_box(g620, (540, 334, 588, 862))},
        {"transcription": "三百卄一", "points": tight_box(g620, (532, 1108, 590, 1298))},
        # Item 23
        {"transcription": "卄三", "points": tight_box(g620, (484, 225, 534, 348))},
        copy.deepcopy(old620[8]),
        {"transcription": "三百卅七", "points": tight_box(g620, (484, 1108, 535, 1260))},
        # Item 24
        {"transcription": "卄四", "points": tight_box(g620, (428, 225, 476, 330))},
        {"transcription": "講𧗱事𫀅禮眉沙", "points": tight_box(g620, (428, 334, 476, 615))},
        {"transcription": "三百五十八", "points": tight_box(g620, (428, 1110, 478, 1295))},
        # Item 25
        {"transcription": "卄五", "points": tight_box(g620, (372, 225, 420, 330))},
        copy.deepcopy(old620[11]),
        {"transcription": "三百七十三", "points": tight_box(g620, (372, 1110, 428, 1295))},
        # Item 26 (restored Col 9)
        {"transcription": "卄六", "points": tight_box(g620, (316, 220, 368, 326))},
        {"transcription": "講𧗱事判察", "points": tight_box(g620, (316, 340, 368, 545))},
        {"transcription": "三百八十八", "points": tight_box(g620, (318, 1110, 370, 1298))},
        # Item 27 (restored Col 10)
        {"transcription": "卄七", "points": tight_box(g620, (262, 236, 310, 326))},
        {"transcription": "講𧗱地獄", "points": tight_box(g620, (262, 340, 312, 512))},
        {"transcription": "四百一", "points": tight_box(g620, (264, 1110, 314, 1252))},
    ]
    ch_entries[fn620][1][:] = new620

    fn015 = f"{pfx}.015.jpg"
    g015 = cv2.imread(str(vi_dir / fn015), cv2.IMREAD_GRAYSCALE)
    old015 = vi_entries[fn015][1]
    assert len(old015) == 13
    new015 = copy.deepcopy(old015) + [
        {"transcription": "401", "points": tight_box(g015, (815, 1118, 882, 1160))}
    ]
    vi_entries[fn015][1][:] = new015

    # 5. CH 619.jpg (Items 28..37) & VI 016.jpg
    fn619 = f"{pfx}.619.jpg"
    g619 = cv2.imread(str(ch_dir / fn619), cv2.IMREAD_GRAYSCALE)
    old619 = ch_entries[fn619][1]
    assert len(old619) == 17
    old619[11]["transcription"] = "卅四𠰺𧗱事濫𦎛仁德云云"
    old619[13]["transcription"] = "𠰺於生能求願共德主𡗶云云"
    # Fix 卉->卅 across old619 where printed 卅 (items 30..37): cols idx
    col_specs_619 = [
        # Item 28 (old619[0]: split 卄八 + title)
        (
            [
                {"transcription": "卄八", "points": tight_box(g619, (708, 228, 754, 330))},
                {"transcription": "講𧗱天堂𱺵准重望𢝙尾云云", "points": tight_box(g619, (708, 334, 754, 782))},
            ],
            "四百十四", (698, 1096, 756, 1298),
        ),
        (
            [{"transcription": "卄九", "points": old619[1]["points"]}, copy.deepcopy(old619[2])],
            "四百卅", (652, 1076, 704, 1220),
        ),
        (
            [{"transcription": "卅", "points": old619[3]["points"]}, copy.deepcopy(old619[4])],
            "四百五十三", (600, 1098, 648, 1285),
        ),
        (
            [{"transcription": "卅一", "points": old619[5]["points"]}, copy.deepcopy(old619[6])],
            "四百六十三", (544, 1098, 594, 1285),
        ),
        (
            [{"transcription": "卅二", "points": old619[7]["points"]}, copy.deepcopy(old619[8])],
            "四百八十三", (488, 1098, 536, 1285),
        ),
        (
            [{"transcription": "卅三", "points": old619[9]["points"]}, copy.deepcopy(old619[10])],
            "四百九十七", (432, 1098, 480, 1286),
        ),
        (
            [
                {"transcription": "卅四", "points": tight_box(g619, (380, 228, 426, 332))},
                {"transcription": "𠰺𧗱事濫𦎛仁德云云", "points": tight_box(g619, (380, 334, 426, 684))},
            ],
            "五百十五", (382, 1102, 424, 1248),
        ),
        (
            [{"transcription": "卅五", "points": old619[12]["points"]}, copy.deepcopy(old619[13])],
            "五百卄九", (326, 1102, 366, 1250),
        ),
        (
            [{"transcription": "卅六", "points": old619[14]["points"]}, copy.deepcopy(old619[15])],
            "五百四十", (268, 1100, 325, 1296),
        ),
        (
            [
                {"transcription": "卅七", "points": tight_box(g619, (214, 228, 262, 332))},
                {"transcription": "呐𧗱几讀經在天麻庄補𢚸迷事罪時云云", "points": tight_box(g619, (214, 334, 262, 956))},
            ],
            "五百五十五", (212, 1100, 268, 1298),
        ),
    ]
    new619 = []
    for col_bxs, pg_txt, pg_roi in col_specs_619:
        new619.extend(col_bxs)
        new619.append({"transcription": pg_txt, "points": tight_box(g619, pg_roi)})
    ch_entries[fn619][1][:] = new619

    fn016 = f"{pfx}.016.jpg"
    g016 = cv2.imread(str(vi_dir / fn016), cv2.IMREAD_GRAYSCALE)
    old016 = vi_entries[fn016][1]
    assert len(old016) == 18
    items016 = [
        ("28 -", old016[0:2], "414", (118, 240, 192, 278), (790, 282, 848, 322)),
        ("29 -", old016[2:4], "430", (118, 350, 192, 390), (790, 392, 848, 434)),
        ("30 -", old016[4:6], "453", (118, 462, 192, 500), (782, 502, 848, 542)),
        ("31 -", old016[6:8], "463", (118, 572, 192, 612), (790, 612, 848, 654)),
        ("32 -", old016[8:11], "483", (118, 682, 192, 722), (790, 764, 848, 804)),
        ("33 -", old016[11:12], "497", (118, 832, 192, 872), (790, 834, 848, 874)),
        ("34 -", old016[12:13], "515", (118, 902, 192, 942), (790, 902, 848, 944)),
        ("35 -", old016[13:15], "529", (118, 972, 192, 1012), (790, 1014, 848, 1054)),
        ("36 -", old016[15:16], "540", (118, 1084, 192, 1124), (790, 1084, 848, 1126)),
        ("37 -", old016[16:18], "555", (118, 1154, 192, 1194), (790, 1196, 848, 1236)),
    ]
    new016 = []
    for n_txt, t_bxs, p_txt, n_roi, p_roi in items016:
        new016.append({"transcription": n_txt, "points": tight_box(g016, n_roi)})
        new016.extend(copy.deepcopy(t_bxs))
        new016.append({"transcription": p_txt, "points": tight_box(g016, p_roi)})
    vi_entries[fn016][1][:] = new016

    # 6. CH 618.jpg (Items 38..41 + 目錄終) & VI 017.jpg
    fn618 = f"{pfx}.618.jpg"
    g618 = cv2.imread(str(ch_dir / fn618), cv2.IMREAD_GRAYSCALE)
    old618 = ch_entries[fn618][1]
    assert len(old618) == 4
    specs618 = [
        ("卅八", old618[0], "五百六十五", (752, 232, 800, 318), (750, 1100, 800, 1286)),
        ("卅九", old618[1], "五百八十二", (696, 232, 748, 318), (696, 1102, 745, 1286)),
        ("四十", old618[2], "五百九十三", (640, 224, 690, 318), (638, 1100, 688, 1286)),
        ("四十一", old618[3], "六百九", (576, 232, 634, 354), (584, 1100, 634, 1218)),
    ]
    new618 = []
    for n_txt, body_bx, p_txt, n_roi, p_roi in specs618:
        new618.append({"transcription": n_txt, "points": tight_box(g618, n_roi)})
        new618.append(copy.deepcopy(body_bx))
        new618.append({"transcription": p_txt, "points": tight_box(g618, p_roi)})
    new618.append({"transcription": "目錄終", "points": tight_box(g618, (308, 390, 372, 650))})
    ch_entries[fn618][1][:] = new618

    fn017 = f"{pfx}.017.jpg"
    g017 = cv2.imread(str(vi_dir / fn017), cv2.IMREAD_GRAYSCALE)
    old017 = vi_entries[fn017][1]
    assert len(old017) == 9
    new017 = [
        {"transcription": "38 -", "points": tight_box(g017, (148, 242, 220, 282))},
        copy.deepcopy(old017[0]), copy.deepcopy(old017[1]),
        {"transcription": "565", "points": tight_box(g017, (812, 278, 874, 318))},
        {"transcription": "39 -", "points": tight_box(g017, (148, 368, 220, 410))},
        copy.deepcopy(old017[3]), copy.deepcopy(old017[4]),
        {"transcription": "582", "points": tight_box(g017, (812, 404, 874, 444))},
        {"transcription": "40 -", "points": tight_box(g017, (148, 495, 220, 536))},
        copy.deepcopy(old017[5]), copy.deepcopy(old017[6]),
        {"transcription": "593", "points": tight_box(g017, (812, 532, 874, 572))},
        {"transcription": "41 -", "points": tight_box(g017, (148, 620, 220, 662))},
        copy.deepcopy(old017[7]),
        {"transcription": "609", "points": tight_box(g017, (812, 616, 874, 656))},
        copy.deepcopy(old017[8]),
    ]
    vi_entries[fn017][1][:] = new017


def fix_ch_headers_and_borders(book_dir: Path, prefix: str, ch_entries: Dict[str, Any], is_t1: bool) -> Dict[str, int]:
    stats = {"added_headers": 0, "removed_borders": 0}
    ch_dir = book_dir / "ch"

    if is_t1:
        # 616.jpg missing book title + 調次壹
        fn616 = f"{prefix}.616.jpg"
        g616 = cv2.imread(str(ch_dir / fn616), cv2.IMREAD_GRAYSCALE)
        bxs616 = ch_entries[fn616][1]
        if bxs616[0]["transcription"].startswith("因爲意芇"):
            ch_entries[fn616][1][:] = [
                {"transcription": "𱏺𠰺等濫𠊚所命", "points": tight_box(g616, (706, 368, 822, 1068))},
                {"transcription": "調次壹", "points": tight_box(g616, (654, 610, 716, 865))},
            ] + bxs616
            stats["added_headers"] += 2

        # 344.jpg missing 調次𨑮𠃩
        fn344 = f"{prefix}.344.jpg"
        g344 = cv2.imread(str(ch_dir / fn344), cv2.IMREAD_GRAYSCALE)
        bxs344 = ch_entries[fn344][1]
        if not bxs344[0]["transcription"].startswith("調次"):
            ch_entries[fn344][1][:] = [
                {"transcription": "調次𨑮𠃩", "points": tight_box(g344, (746, 584, 814, 848))}
            ] + bxs344
            stats["added_headers"] += 1
    else:
        # T2 674.jpg missing 調次𠄩𨑮没
        fn674 = f"{prefix}.674.jpg"
        g674 = cv2.imread(str(ch_dir / fn674), cv2.IMREAD_GRAYSCALE)
        bxs674 = ch_entries[fn674][1]
        if not bxs674[0]["transcription"].startswith("調次"):
            ch_entries[fn674][1][:] = [
                {"transcription": "調次𠄩𨑮没", "points": tight_box(g674, (724, 530, 810, 868))}
            ] + bxs674
            stats["added_headers"] += 1

        # T2 490.jpg missing 調次𠀧𨑮𠄩
        fn490 = f"{prefix}.490.jpg"
        g490 = cv2.imread(str(ch_dir / fn490), cv2.IMREAD_GRAYSCALE)
        bxs490 = ch_entries[fn490][1]
        if not bxs490[0]["transcription"].startswith("調次"):
            ch_entries[fn490][1][:] = [
                {"transcription": "調次𠀧𨑮𠄩", "points": tight_box(g490, (726, 490, 822, 868))}
            ] + bxs490
            stats["added_headers"] += 1

        # T2 672.jpg left spine hallucinations ("等濫𠊚所命", "三百一") outside frame (x < 190)
        fn672 = f"{prefix}.672.jpg"
        kept672 = []
        for b in ch_entries[fn672][1]:
            x1, _, x2, _ = box_rect(b)
            t = b["transcription"]
            if x2 < 200 and t in ("等濫𠊚所命", "三百一"):
                stats["removed_borders"] += 1
            else:
                kept672.append(b)
        ch_entries[fn672][1][:] = kept672

    # Audit & strip left-border ornament hallucinations across all pages
    for fn, (_, boxes) in ch_entries.items():
        if fn.endswith((".624.jpg", ".623.jpg", ".622.jpg", ".621.jpg", ".620.jpg", ".619.jpg", ".618.jpg")):
            continue
        cleaned = []
        for idx, b in enumerate(boxes):
            t = b["transcription"]
            x1, _, x2, _ = box_rect(b)
            if idx >= 10 and x1 < 230 and (x2 - x1) < 60 and any(tok in t for tok in ORNAMENT_TOKENS):
                stats["removed_borders"] += 1
                continue
            cleaned.append(b)
        boxes[:] = cleaned

    return stats


def _is_phonetic_compat(table: ReadingTable, ch: str, syl: str) -> bool:
    rs = table.readings(ch)
    if not rs:
        return False
    return syllable_key(syl) in rs


def clean_vi_notes_headers_and_typos(
    book_dir: Path,
    book_name: str,
    ch_entries: Dict[str, Any],
    vi_entries: Dict[str, Any],
    table: ReadingTable,
    is_t1: bool,
) -> Dict[str, int]:
    stats = {"notes_stripped": 0, "headers_removed": 0, "direct_typos": 0, "paired_typos": 0}
    pfx = book_name

    # 1. Strip note marks, stray headers, and verified single-page / punctuation OCR errors
    for fn, (_, boxes) in vi_entries.items():
        kept = []
        for bi, b in enumerate(boxes):
            t = nfc(b["transcription"])
            if is_t1 and fn == f"{pfx}.042.jpg" and t.strip() == "595.)":
                stats["headers_removed"] += 1
                continue
            if is_t1 and fn == f"{pfx}.308.jpg" and t.strip() == "- 310 - . ( 327 )":
                stats["headers_removed"] += 1
                continue
            t_new, n_sub = NOTE_MARK_RE.subn("", t)
            if n_sub:
                stats["notes_stripped"] += n_sub
                t = t_new
            # Broken spacing & verified direct OCR fixes
            orig = t
            for old, new in [
                ("linh.hồn", "linh hồn"),
                ("chẳn g", "chẳng"),
                ("bở i", "bởi"),
                ("T ời", "Trời"),
                ("nhìnnhục", "nhịn nhục"),
                ("Minh Thánh", "Mình Thánh"),
                ("cảm giữ", "cầm giữ"),
                ("bất chước", "bắt chước"),
                ("Bởi dấy", "Bởi đấy"),
                ("bởi dấy", "bởi đấy"),
                ("chó lấy làm", "chớ lấy làm"),
                ("mà chó.", "mà chớ."),
                ("mà chó ", "mà chớ "),
                ("rồi linh hồn", "rỗi linh hồn"),
                ("rối linh hồn", "rỗi linh hồn"),
                ("bổ có đạo", "kẻ có đạo"),
            ]:
                t = t.replace(old, new)
            if t != orig:
                stats["direct_typos"] += 1
            b["transcription"] = t
            kept.append(b)
        boxes[:] = kept

    # 2. Pair-verified VI token replacements against aligned CH page pairs
    # Only replace ambiguous tokens (dũ->dữ, chúng->chưng, đường->dường, mất->mắt, di->đi, đáng->đấng, đối->dối, dời->đời, bốn->bổn)
    # when DP alignment on that exact page pair links that VI token to the exact confirming CH character!
    imap = json.loads((book_dir / f"{book_name}_image_map.json").read_text(encoding="utf-8"))["pairs"]

    def _pair_cost(nc: str, vs: str) -> float:
        return 0.0 if _is_phonetic_compat(table, nc, vs) else 1.0

    for pair in imap:
        c_imgs = pair.get("ch", [])
        v_imgs = pair.get("vi", [])
        if not c_imgs or not v_imgs:
            continue
        if is_t1 and any(c.endswith((".624.jpg", ".623.jpg", ".622.jpg", ".621.jpg", ".620.jpg", ".619.jpg", ".618.jpg")) for c in c_imgs):
            continue

        ch_stream = "".join(
            "".join(nfc(b["transcription"]).split())
            for ci in c_imgs
            for b in ch_entries.get(ci, ("", []))[1]
        )
        n_toks = nom_tokens(ch_stream)
        n_chars = [t.text for t in n_toks]

        # Build VI token table preserving exact location (vi_img, box_idx, char_start, char_end, raw_token)
        v_locs: List[Tuple[str, int, int, int, str]] = []
        v_syls: List[str] = []
        for vi in v_imgs:
            for bi, b in enumerate(vi_entries.get(vi, ("", []))[1]):
                txt = nfc(b["transcription"])
                for tk in vi_tokens(txt):
                    v_locs.append((vi, bi, tk.start, tk.end, tk.text))
                    v_syls.append(tk.text)

        if not n_chars or not v_syls:
            continue

        _, ops = edit_script(n_chars, v_syls, _pair_cost, 1.0)
        # Collect confirmed box-level edits per (vi_img, box_idx): list of (start, end, new_tok)
        edits_by_box: Dict[Tuple[str, int], List[Tuple[int, int, str]]] = {}
        for op, i, j in ops:
            if op != "s":
                continue
            nc = n_chars[i]
            vi_img, bi, s0, e0, vtok = v_locs[j]
            vlow = vtok.lower()
            prev_ch = n_chars[i - 1] if i > 0 else ""
            next_ch = n_chars[i + 1] if i + 1 < len(n_chars) else ""
            prev_vi = v_syls[j - 1].lower() if j > 0 else ""
            next_vi = v_syls[j + 1].lower() if j + 1 < len(v_syls) else ""

            rep = None
            if nc == "與" and vlow == "dũ":
                rep = "Dữ" if vtok[0].isupper() else "dữ"
            elif nc in ("烝", "蒸") and vlow in ("chúng", "chứng") and (prev_ch == "爲" or prev_vi == "vì"):
                rep = "Chưng" if vtok[0].isupper() else "chưng"
            elif nc == "𱻌" and vlow == "đường":
                rep = "Dường" if vtok[0].isupper() else "dường"
            elif nc == "𬑉" and vlow == "mất" and (prev_ch == "昆" or prev_vi == "con"):
                rep = "Mắt" if vtok[0].isupper() else "mắt"
            elif nc == "𠫾" and vlow == "di":
                rep = "Đi" if vtok[0].isupper() else "đi"
            elif nc == "等" and vlow in ("đáng", "dáng"):
                rep = "Đấng" if vtok[0].isupper() else "đấng"
            elif nc == "嚉" and vlow == "đối" and (next_ch == "詐" or prev_vi in ("nói", "hay", "kẻ") or next_vi == "trá"):
                rep = "Dối" if vtok[0].isupper() else "dối"
            elif nc == "代" and vlow == "dời":
                rep = "Đời" if vtok[0].isupper() else "đời"
            elif nc == "本" and vlow == "bốn" and (next_ch == "道" or next_vi == "đạo"):
                rep = "Bổn" if vtok[0].isupper() else "bổn"

            if rep is not None and rep != vtok:
                edits_by_box.setdefault((vi_img, bi), []).append((s0, e0, rep))

        # Apply edits from right to left so character offsets remain valid
        for (vi_img, bi), box_edits in edits_by_box.items():
            box_edits.sort(key=lambda x: x[0], reverse=True)
            txt = nfc(vi_entries[vi_img][1][bi]["transcription"])
            for s0, e0, rep in box_edits:
                txt = txt[:s0] + rep + txt[e0:]
                stats["paired_typos"] += 1
            vi_entries[vi_img][1][bi]["transcription"] = txt

    return stats


def rebuild_char_labels(book_dir: Path, ch_order: List[str], ch_entries: Dict[str, Any]) -> None:
    char_lines: List[str] = []
    state_lines: List[str] = []
    for img in ch_order:
        rel, boxes = ch_entries[img]
        char_boxes = PPOCRAdapter.split_boxes_to_chars(boxes)
        char_lines.append(f"{rel}\t{json.dumps(char_boxes, ensure_ascii=False)}\n")
        state_lines.append(PPOCRAdapter.format_state_entry("ch", img))
    (book_dir / "ch" / "Label_char.txt").write_text("".join(char_lines), encoding="utf-8")
    (book_dir / "ch" / "fileState_char.txt").write_text("".join(state_lines), encoding="utf-8")


def save_overlay_preview(ch_entries: Dict[str, Any], vi_entries: Dict[str, Any]) -> None:
    out_dir = Path("/tmp/crops/toc_overlays")
    out_dir.mkdir(parents=True, exist_ok=True)
    pfx = "T1_Sách Dạy Đấng Làm Người Sửa Mình (Tập 1)"
    for sub, entries, fns in [
        ("ch", ch_entries, ["622.jpg", "621.jpg", "620.jpg", "619.jpg", "618.jpg", "616.jpg", "344.jpg"]),
        ("vi", vi_entries, ["013.jpg", "014.jpg", "015.jpg", "016.jpg", "017.jpg"]),
    ]:
        for sfx in fns:
            fn = f"{pfx}.{sfx}"
            im = cv2.imread(str(T1_DIR / sub / fn))
            for idx, b in enumerate(entries[fn][1]):
                x1, y1, x2, y2 = box_rect(b)
                color = (0, 140, 255) if len(b["transcription"]) <= 5 else (0, 160, 0)
                cv2.rectangle(im, (x1, y1), (x2, y2), color, 2)
                cv2.putText(im, str(idx), (max(0, x1 - 18), max(14, y1 + 12)), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (200, 0, 0), 1)
            cv2.imwrite(str(out_dir / f"{sub}_{sfx}"), im)


def main() -> None:
    table = ReadingTable.from_paths([
        ROOT_DIR / "data/entries/btcn.jsonl",
        ROOT_DIR / "data/entries/dnqatv_wikisource.jsonl",
        ROOT_DIR / "data/entries/dv.jsonl",
        ROOT_DIR / "data/entries/hannom_rcv.jsonl",
        ROOT_DIR / "data/entries/hvdic.jsonl",
        ROOT_DIR / "data/entries/unihan.jsonl",
        ROOT_DIR / "configs/extra_pua_readings.csv",
        ROOT_DIR / "configs/catholic_nom_readings.csv",
    ])

    for tag, book_dir, bak_sub, is_t1 in [
        ("T1", T1_DIR, BACKUP_DIR / "t1", True),
        ("T2", T2_DIR, BACKUP_DIR / "t2", False),
    ]:
        # Always start cleanly from backup if available so script is 100% idempotent!
        ch_src = bak_sub / "Label.txt" if (bak_sub / "Label.txt").is_file() else (book_dir / "ch" / "Label.txt")
        vi_src = bak_sub / "vi_Label.txt" if (bak_sub / "vi_Label.txt").is_file() else (book_dir / "vi" / "Label.txt")
        ch_order, ch_entries = load_label(ch_src)
        vi_order, vi_entries = load_label(vi_src)

        if is_t1:
            build_toc_boxes_t1(ch_entries, vi_entries)

        ch_stats = fix_ch_headers_and_borders(book_dir, book_dir.name, ch_entries, is_t1=is_t1)
        vi_stats = clean_vi_notes_headers_and_typos(book_dir, book_dir.name, ch_entries, vi_entries, table, is_t1=is_t1)

        save_label_from_entries(book_dir / "ch" / "Label.txt", ch_order, ch_entries, "ch", book_dir / "ch" / "fileState.txt")
        save_label_from_entries(book_dir / "vi" / "Label.txt", vi_order, vi_entries, "vi", book_dir / "vi" / "fileState.txt")
        rebuild_char_labels(book_dir, ch_order, ch_entries)

        if is_t1:
            save_overlay_preview(ch_entries, vi_entries)

        print(f"[{tag}] CH stats={ch_stats}, VI stats={vi_stats}")


if __name__ == "__main__":
    main()
