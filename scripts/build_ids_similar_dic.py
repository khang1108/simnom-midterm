"""Build an IDS- and variant-based Top-20 visual similarity table compatible with ocr-nom-align."""

from __future__ import annotations

import argparse
import csv
import json
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List, Set, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "tools" / "ocr-nom-align" / "src"))

from ocr_nom_align.readings import ReadingTable
from ocr_nom_align.suggest import INPUT_COL, SIMILAR_COL, SimilarTable

BINARY_IDC = set("⿰⿱⿴⿵⿶⿷⿸⿹⿺⿻")
TERNARY_IDC = set("⿲⿳")

COMMON_RADICALS = frozenset("口言訁氵忄心扌手亻人彳艹𥫗⺮女木禾示礻衤宀罒穴糸糹阝刀刂日土一丨丿丶")

RADICAL_EQUIV = {
    "訁": "言", "言": "言",
    "忄": "心", "心": "心", "㣺": "心",
    "扌": "手", "手": "手",
    "氵": "水", "水": "水",
    "亻": "人", "人": "人", "彳": "人",
    "糹": "糸", "糸": "糸", "纟": "糸",
    "礻": "示", "示": "示", "衤": "示",
    "艹": "艹", "艸": "艹", "𥫗": "艹", "⺮": "艹",
    "宀": "宀", "罒": "宀", "穴": "宀",
    "刂": "刀", "刀": "刀",
    "犭": "犬", "犬": "犬",
    "飠": "食", "食": "食",
    "𧾷": "口", "足": "口", "口": "口",
    "木": "禾", "禾": "禾",
    "阝": "阝", "卪": "卩", "卩": "卩",
}

CONFUSABLE_ROOT_GROUPS = [
    {"言", "亻", "彳", "氵", "忄", "扌", "禾", "木", "口", "女", "礻", "衤", "足", "𧾷", "阝", "糸"},
    {"艹", "𥫗", "⺮", "宀", "罒", "穴", "田"},
    {"貝", "見", "目", "且"},
    {"卯", "卵", "血", "卩", "印"},
]
CONFUSABLE_LOOKUP: Dict[str, int] = {
    ch: gid for gid, grp in enumerate(CONFUSABLE_ROOT_GROUPS) for ch in grp
}

CONFUSABLE_COMPONENT_GROUPS = [
    {"令", "合", "今", "命"},
    {"兼", "柬", "廉"},
    {"對", "磊", "聶"},
    {"周", "區", "岡", "同"},
    {"僉", "俞", "兪", "侖"},
    {"遷", "匽", "奄", "备", "妻"},
    {"脊", "音"},
    {"田", "艹", "𥫗"},
    {"貝", "貫"},
    {"句", "攵", "攴"},
    {"重", "童"},
    {"共", "巽"},
    {"心", "必"},
]
CONFUSABLE_COMP_MAP: Dict[str, Set[str]] = {}
for grp in CONFUSABLE_COMPONENT_GROUPS:
    for c in grp:
        CONFUSABLE_COMP_MAP.setdefault(c, set()).update(grp - {c})

WHOLE_GLYPH_CONFUSABLES = [
    {"山", "冉", "內", "肉"},
    {"印", "卿", "卯", "𧖱"},
    {"庫", "麻", "庶"},
    {"至", "𡗶", "丕"},
    {"悄", "𧗱"},
    {"卉", "卅", "卄", "廿"},
    {"買", "實"},
    {"答", "苓"},
    {"調", "謳"},
    {"僊", "偃"},
    {"㛪", "𡞕"},
    {"險", "喻", "諭"},
    {"瘠", "瘖"},
    {"思", "芯"},
    {"諫", "謙"},
    {"嚉", "𡂳"},
    {"枚", "拘"},
]
WHOLE_GLYPH_MAP: Dict[str, Set[str]] = {}
for grp in WHOLE_GLYPH_CONFUSABLES:
    for c in grp:
        WHOLE_GLYPH_MAP.setdefault(c, set()).update(grp - {c})


def norm_char(s: str) -> str:
    return unicodedata.normalize("NFC", s.strip())


def parse_ids_first(ids_str: str) -> Tuple[str, List[str]]:
    """Parse an IDS string into (top_operator, direct_child_subtrees)."""
    if not ids_str:
        return ("", [])
    s = ids_str.split("[", 1)[0].strip()
    if not s:
        return ("", [])

    def _consume(pos: int) -> Tuple[str, int]:
        if pos >= len(s):
            return ("", pos)
        ch = s[pos]
        if ch in BINARY_IDC:
            a, p1 = _consume(pos + 1)
            b, p2 = _consume(p1)
            return (ch + a + b, p2)
        if ch in TERNARY_IDC:
            a, p1 = _consume(pos + 1)
            b, p2 = _consume(p1)
            c, p3 = _consume(p2)
            return (ch + a + b + c, p3)
        return (ch, pos + 1)

    op = s[0] if (s[0] in BINARY_IDC or s[0] in TERNARY_IDC) else ""
    if not op:
        return ("", [s[0]])
    arity = 3 if op in TERNARY_IDC else 2
    children: List[str] = []
    pos = 1
    for _ in range(arity):
        sub, pos = _consume(pos)
        if sub:
            children.append(sub)
    return (op, children)


def expand_leaves(subtree: str, ids_map: Dict[str, str], depth: int = 0) -> List[str]:
    if not subtree or depth > 3:
        return []
    op, children = parse_ids_first(subtree)
    if not op and len(subtree) == 1:
        if subtree in ids_map and ids_map[subtree] != subtree:
            sub_op, sub_ch = parse_ids_first(ids_map[subtree])
            if sub_op and sub_ch:
                out: List[str] = []
                for c in sub_ch:
                    out.extend(expand_leaves(c, ids_map, depth + 1))
                return out
        return [subtree]
    out = []
    for c in children:
        out.extend(expand_leaves(c, ids_map, depth + 1))
    return out


def load_structural_data(entries_dir: Path) -> Tuple[Dict[str, str], Dict[str, Set[str]], Dict[str, Set[str]]]:
    ids_map: Dict[str, str] = {}
    variants: Dict[str, Set[str]] = defaultdict(set)
    comp_map: Dict[str, Set[str]] = defaultdict(set)

    with (entries_dir / "cjkvi_ids.jsonl").open("r", encoding="utf-8") as fh:
        for line in fh:
            e = json.loads(line)
            h = norm_char(e.get("head", ""))
            if len(h) != 1:
                continue
            parts = e.get("parts") or {}
            ids_val = norm_char(parts.get("ids", ""))
            if ids_val:
                ids_map.setdefault(h, ids_val)
            for c in parts.get("components") or ():
                nc = norm_char(c)
                if len(nc) == 1 and nc != h:
                    comp_map[h].add(nc)

    mmh_path = entries_dir / "makemeahanzi.jsonl"
    if mmh_path.is_file():
        with mmh_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                e = json.loads(line)
                h = norm_char(e.get("head", ""))
                if len(h) != 1:
                    continue
                parts = e.get("parts") or {}
                ids_val = norm_char(parts.get("ids", ""))
                if ids_val and "？" not in ids_val and h not in ids_map:
                    ids_map[h] = ids_val

    with (entries_dir / "cjkvi_variants.jsonl").open("r", encoding="utf-8") as fh:
        for line in fh:
            e = json.loads(line)
            h = norm_char(e.get("head", ""))
            if len(h) != 1:
                continue
            for rel in e.get("relations") or ():
                to_c = norm_char(rel.get("to", ""))
                if len(to_c) == 1 and to_c != h:
                    variants[h].add(to_c)
                    variants[to_c].add(h)

    return ids_map, variants, comp_map


def collect_target_chars(processed_dir: Path, pua_csv: Path) -> Set[str]:
    chars: Set[str] = set()
    for book_dir in processed_dir.glob("T1_*"):
        lbl = book_dir / "ch" / "Label.txt"
        if lbl.is_file():
            for line in lbl.read_text(encoding="utf-8").splitlines():
                if "\t" not in line:
                    continue
                _, raw = line.split("\t", 1)
                for bx in json.loads(raw):
                    for c in norm_char(bx.get("transcription", "")):
                        if not c.isspace() and c not in "。！？；：「」『』（）[]":
                            chars.add(c)
    if pua_csv.is_file():
        with pua_csv.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                c = norm_char(row.get("char", ""))
                if len(c) == 1 and c != "〓":
                    chars.add(c)
    return chars


def _same_root_or_comp_group(a: str, b: str) -> bool:
    if a == b or RADICAL_EQUIV.get(a, a) == RADICAL_EQUIV.get(b, b):
        return True
    ga = CONFUSABLE_LOOKUP.get(a)
    if ga is not None and ga == CONFUSABLE_LOOKUP.get(b):
        return True
    return b in CONFUSABLE_COMP_MAP.get(a, ())


def build_similarity_table(
    entries_dir: Path,
    reading_paths: List[Path],
    processed_dir: Path,
    pua_csv: Path,
    out_csv: Path,
    top_k: int = 20,
) -> int:
    table = ReadingTable.from_paths(reading_paths)
    known_chars: Set[str] = set(table._map.keys())
    ids_map, variants, comp_map = load_structural_data(entries_dir)
    corpus_chars = collect_target_chars(processed_dir, pua_csv)

    all_pool = known_chars | corpus_chars | set(ids_map.keys()) | set(variants.keys())
    parsed: Dict[str, Tuple[str, List[str]]] = {}
    leaves: Dict[str, List[str]] = {}
    rad_leaves: Dict[str, Set[str]] = {}

    by_op_child0: Dict[Tuple[str, str], Set[str]] = defaultdict(set)
    by_op_child1: Dict[Tuple[str, str], Set[str]] = defaultdict(set)
    by_any_comp: Dict[str, Set[str]] = defaultdict(set)
    by_nonrad_leaf: Dict[str, Set[str]] = defaultdict(set)

    for ch in all_pool:
        op, chs = parse_ids_first(ids_map.get(ch, ch))
        parsed[ch] = (op, chs)
        lf = expand_leaves(ids_map.get(ch, ch), ids_map)
        leaves[ch] = lf
        rad_leaves[ch] = {RADICAL_EQUIV.get(c, c) for c in (lf or [ch])}
        if ch not in known_chars:
            continue
        if op and len(chs) >= 2:
            by_op_child0[(op, chs[0])].add(ch)
            for tail in chs[1:]:
                by_op_child1[(op, tail)].add(ch)
                by_any_comp[tail].add(ch)
            by_any_comp[chs[0]].add(ch)
        for c in lf:
            if c not in COMMON_RADICALS:
                by_nonrad_leaf[c].add(ch)
            if len(c) == 1:
                by_any_comp[c].add(ch)
        for c in comp_map.get(ch, ()):
            by_any_comp[c].add(ch)

    targets = sorted(corpus_chars | (set(WHOLE_GLYPH_MAP.keys()) & known_chars))

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with out_csv.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow([INPUT_COL, SIMILAR_COL])

        for ch in targets:
            scores: Counter[str] = Counter()
            op, chs = parsed.get(ch, ("", [ch]))
            ch_lf = set(leaves.get(ch, [ch]))
            ch_nonrad_lf = ch_lf - COMMON_RADICALS
            ch_rads = rad_leaves.get(ch, {ch})
            ch_all_parts = set(chs) | comp_map.get(ch, set()) | ch_lf

            # 0. Whole-glyph woodblock confusables
            for w in WHOLE_GLYPH_MAP.get(ch, ()):
                if w in known_chars and w != ch:
                    scores[w] += 14.0

            # 1. Direct CJKVI variants (1-hop & 2-hop)
            for v1 in variants.get(ch, ()):
                if v1 in known_chars and v1 != ch:
                    scores[v1] += 12.0
                for v2 in variants.get(v1, ()):
                    if v2 in known_chars and v2 != ch:
                        scores[v2] += 6.0

            # 2. Structural IDS sibling matching
            if op and len(chs) >= 2:
                c0 = chs[0]
                tails = chs[1:]
                # Shared right/bottom phonetic component
                for tail in tails:
                    for cand in by_op_child1.get((op, tail), ()):
                        if cand == ch:
                            continue
                        scores[cand] += 11.0
                        cand_chs = parsed.get(cand, ("", []))[1]
                        if cand_chs and _same_root_or_comp_group(c0, cand_chs[0]):
                            scores[cand] += 3.0
                    for cand in by_any_comp.get(tail, ()):
                        if cand != ch:
                            scores[cand] += 4.5
                    # Confusable right/bottom component paired with same/equiv left/top radical
                    for eq_tail in CONFUSABLE_COMP_MAP.get(tail, ()):
                        for cand in by_op_child1.get((op, eq_tail), ()):
                            if cand == ch:
                                continue
                            cand_chs = parsed.get(cand, ("", []))[1]
                            if cand_chs and _same_root_or_comp_group(c0, cand_chs[0]):
                                scores[cand] += 10.0
                # Shared left/top radical + confusable right component
                c0_alts = {c0} | CONFUSABLE_COMP_MAP.get(c0, set())
                for c0_alt in c0_alts:
                    for cand in by_op_child0.get((op, c0_alt), ()):
                        if cand == ch:
                            continue
                        cand_chs = parsed.get(cand, ("", []))[1]
                        if len(cand_chs) >= 2 and any(_same_root_or_comp_group(t, cand_chs[1]) for t in tails):
                            scores[cand] += 9.5

            # 3. Direct containment (missing or added radical)
            if len(ch) == 1:
                for cand in by_any_comp.get(ch, ()):
                    if cand != ch:
                        scores[cand] += 6.0
                for sub in ch_all_parts:
                    if sub in known_chars and sub != ch:
                        scores[sub] += 5.5

            # 4. Bounded candidate expansion via non-radical leaves
            cand_pool: Set[str] = set(scores.keys())
            if ch_nonrad_lf:
                leaf_hits: Counter[str] = Counter()
                for lf in ch_nonrad_lf:
                    for c in by_nonrad_leaf.get(lf, ()):
                        leaf_hits[c] += 1
                cand_pool |= {c for c, _ in leaf_hits.most_common(120)}

            for cand in cand_pool:
                if cand == ch or cand not in known_chars:
                    continue
                cand_lf = set(leaves.get(cand, [cand]))
                cand_rads = rad_leaves.get(cand, {cand})
                inter = len(ch_lf & cand_lf)
                union = len(ch_lf | cand_lf) or 1
                rad_inter = len(ch_rads & cand_rads)
                rad_union = len(ch_rads | cand_rads) or 1
                jacc = (inter / union) * 4.5 + (rad_inter / rad_union) * 1.5
                cand_op, _ = parsed.get(cand, ("", []))
                op_bonus = 1.5 if (op and op == cand_op) else 0.0
                corpus_bonus = 1.0 if cand in corpus_chars else 0.0
                scores[cand] += jacc + op_bonus + corpus_bonus

            top20 = [c for c, _ in scores.most_common(top_k)]
            if top20:
                writer.writerow([ch, repr(top20)])
                written += 1

    return written


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate configs/ids_similar_dic.csv from CJKVI IDS + variants.")
    parser.add_argument("--out", type=Path, default=ROOT_DIR / "configs" / "ids_similar_dic.csv")
    args = parser.parse_args()

    reading_paths = [
        ROOT_DIR / "data" / "entries" / "btcn.jsonl",
        ROOT_DIR / "data" / "entries" / "dnqatv_wikisource.jsonl",
        ROOT_DIR / "data" / "entries" / "dv.jsonl",
        ROOT_DIR / "data" / "entries" / "hannom_rcv.jsonl",
        ROOT_DIR / "data" / "entries" / "hvdic.jsonl",
        ROOT_DIR / "data" / "entries" / "unihan.jsonl",
        ROOT_DIR / "configs" / "extra_pua_readings.csv",
        ROOT_DIR / "configs" / "catholic_nom_readings.csv",
    ]
    n = build_similarity_table(
        entries_dir=ROOT_DIR / "data" / "entries",
        reading_paths=reading_paths,
        processed_dir=ROOT_DIR / "data" / "processed",
        pua_csv=ROOT_DIR / "configs" / "pua_to_unicode.csv",
        out_csv=args.out,
    )
    tbl = SimilarTable.load(args.out)
    print(f"Wrote {n} entries to {args.out} (parse_errors={tbl.parse_errors})")
    expected = {
        "嚉": "𡂳", "𨇒": "𡂳", "思": "芯", "諫": "謙", "答": "苓",
        "種": "𢝆", "印": "𧖱", "卿": "𧖱", "僊": "偃", "㛪": "𡞕",
        "瘠": "瘖", "買": "實", "山": "冉", "險": "喻", "調": "謳",
        "庫": "麻", "枚": "拘", "拱": "𪮙",
    }
    for src, tgt in expected.items():
        sims = tbl.similar(src)
        rank = sims.index(tgt) + 1 if tgt in sims else -1
        print(f"  {src} -> want {tgt} (rank={rank}): {sims[:8]}")


if __name__ == "__main__":
    main()
