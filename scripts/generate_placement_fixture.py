#!/usr/bin/env python3
"""Generate fixtures/placement-roll.json: the canonical 20-point roll.

The numbers encode the task's disclosure constraints exactly:

* 20 collection points, each collecting one container kind;
* every point reports 100 local appellations -> 2000 vocabulary rows;
* East district (east-quay) has 9 points;
* citywide paper-sack (纸袋) points total 15;
* East x paper-sack is the protected cell with the true count 4, which is the
  top of the only admissible release bucket [0, 4] ("不足五处").

The arithmetic is tight: the 11 non-East points must all be paper-sack because
non-East paper-sack = 15 - 4 = 11. The five non-paper containers therefore all
sit in East (4 paper + 5 other = 9 East points).
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "fixtures" / "placement-roll.json"

CONTAINER_ZH = {
    "paper-sack": "纸袋叫法",
    "hard-plastics": "硬塑料桶叫法",
    "residual": "其他垃圾桶叫法",
    "glass-bell": "玻璃铃桶叫法",
    "staffed-dropoff": "人工投放点叫法",
}

# (district, container, number of points) — row/column margins described above.
MATRIX = [
    ("east-quay", "paper-sack", 4),
    ("east-quay", "hard-plastics", 2),
    ("east-quay", "residual", 1),
    ("east-quay", "glass-bell", 1),
    ("east-quay", "staffed-dropoff", 1),
    ("west-yard", "paper-sack", 5),
    ("old-town", "paper-sack", 4),
    ("south-market", "paper-sack", 2),
]

TERMS_PER_POINT = 100


def build():
    points = []
    for district, container, count in MATRIX:
        for index in range(1, count + 1):
            point_id = f"{district}-{container}-{index:02d}"
            prefix = CONTAINER_ZH[container]
            terms = [f"{prefix}{position:03d}" for position in range(1, TERMS_PER_POINT + 1)]
            points.append({
                "point_id": point_id,
                "district": district,
                "container": container,
                "terms": terms,
            })
    roll = {
        "roll_id": "canonical-placement-20",
        "source": "二十收集点各报一百叫法台账（布点公报基线）",
        "points": points,
    }
    return roll


def main():
    roll = build()
    raw = json.dumps(roll, ensure_ascii=False, separators=(",", ":"))
    OUT.write_text(raw + "\n", encoding="utf-8")
    point_total = len(roll["points"])
    term_total = sum(len(p["terms"]) for p in roll["points"])
    east = sum(1 for p in roll["points"] if p["district"] == "east-quay")
    paper = sum(1 for p in roll["points"] if p["container"] == "paper-sack")
    east_paper = sum(1 for p in roll["points"]
                     if p["district"] == "east-quay" and p["container"] == "paper-sack")
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")
    print(f"points={point_total} terms={term_total} east={east} paper={paper} east_paper={east_paper}")


if __name__ == "__main__":
    main()
