"""Render the two source excerpts for the short report's appendix."""

import csv
import json
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
BOOK = ROOT / "data/processed/T1_Sách Dạy Đấng Làm Người Sửa Mình (Tập 2)"
OUTPUT = ROOT / "docs/report/images"


def read_boxes(page, labels):
    for line in (page.parent / labels).read_text(encoding="utf-8").splitlines():
        name, data = line.split("\t", 1)
        if Path(name).name == page.name:
            return json.loads(data)
    raise ValueError(f"Missing labels for {page.name}")


def render_excerpt(page, boxes, margin, filename, highlight=None):
    points = [p for box in boxes for p in box["points"]]
    with Image.open(page) as source:
        image = source.convert("RGB")
    if highlight:
        polygon = [tuple(p) for p in highlight["points"]]
        ImageDraw.Draw(image).line(polygon + polygon[:1], fill="#ad302b", width=2)
    xs, ys = zip(*points)
    area = (max(0, min(xs) - margin), max(0, min(ys) - margin),
            min(image.width, max(xs) + margin), min(image.height, max(ys) + margin))
    image.crop(area).save(OUTPUT / filename)


def main():
    record = json.loads(next(BOOK.glob("*_placeholder_map.json")).read_text())["placeholders"][0]
    with next(BOOK.glob("*.csv")).open(encoding="utf-8-sig", newline="") as stream:
        sentence = next(row for row in csv.DictReader(stream)
                        if row["sentence_id"] == record["align"]["sentence_id"])
    label = record["label"]
    ch = BOOK / "ch" / label["img_id"]
    char = read_boxes(ch, "Label_char.txt")[label["char_box_index"]]
    assert char["transcription"] == sentence["ch_txt"][record["align"]["pos"]] == "〓"
    render_excerpt(ch, [char], 22, "t2_387_unencoded_glyph.png", highlight=char)

    vi = next((BOOK / "vi").glob("*.294.jpg"))
    lines = read_boxes(vi, "Label.txt")
    selected = [line for line in lines if "công nghiệp" in line["transcription"]
                or "lớn lắm ru" in line["transcription"]]
    assert len(selected) == 2 and "công nghiệp và nhân đức lớn lắm ru" in sentence["vi_txt"]
    render_excerpt(vi, selected, 7, "t2_294_reading_excerpt.png")


if __name__ == "__main__":
    main()
