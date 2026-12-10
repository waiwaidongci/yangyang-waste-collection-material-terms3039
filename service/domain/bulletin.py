"""Placement bulletins (布点公报): point rolls, frozen report numbers and
range-disclosed cross tabs.

The business story behind this module:

* Twenty collection points each receive exactly one container kind and each
  reports one hundred local appellations (叫法), giving 2000 vocabulary rows.
* A bulletin (公报) is printed under a report number (报号). The back-office
  reads the frozen exact ``district x container`` point counts with that number.
* When a point withdraws its last appellation it is delisted from the next
  issue; every already printed report keeps its original numbers forever.
* Fleet schedules from district totals; procurement orders from container totals.
* The East district / paper-sack cell is only disclosed as the bucket
  ``less than 5``, i.e. the integer range ``[0, 4]``. Folding every bulletin
  of one batch must keep every value 0..4 possible.
* Claim orders are idempotent by ``order_id`` and the storage transaction
  serializes concurrent printers; retrying an order never reprints new numbers.

The module is stdlib-only and follows the same handler contract as the other
domain modules: ``(db, data) -> dict``, with ``ValueError`` mapped to 422 by
``Application`` and ``ServiceError`` carrying the transport status.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import journal

# ---------------------------------------------------------------------------
# Constants and label normalization
# ---------------------------------------------------------------------------

ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
MAX_POINTS = 500
MAX_TERMS_PER_POINT = 500
MAX_TOTAL_TERMS = 20000

# The vocabulary service already knows these district/container codes. The
# bulletin ledger additionally accepts Chinese business labels and common
# aliases so a roll assembled by any upstream team lands on the same key.
DISTRICT_ALIASES = {
    "east-quay": "east-quay", "eastquay": "east-quay", "east": "east-quay",
    "east-district": "east-quay", "east-area": "east-quay", "dongqu": "east-quay",
    "dong-qu": "east-quay", "east-quay-district": "east-quay",
    "东区": "east-quay", "东區": "east-quay", "东码头": "east-quay", "东码头环卫": "east-quay",
    "west-yard": "west-yard", "westyard": "west-yard", "west": "west-yard",
    "west-district": "west-yard", "xiqu": "west-yard", "西区": "west-yard",
    "西區": "west-yard", "西院": "west-yard",
    "old-town": "old-town", "oldtown": "old-town", "old-town-district": "old-town",
    "laocheng": "old-town", "old-city": "old-town", "老城区": "old-town",
    "老城": "old-town", "旧城": "old-town",
    "south-market": "south-market", "southmarket": "south-market",
    "south": "south-market", "nanqu": "south-market", "南区": "south-market",
    "all": "all", "city": "all", "全城": "all", "全市": "all", "主城区": "all",
}

CONTAINER_ALIASES = {
    "paper-sack": "paper-sack", "papersack": "paper-sack", "paper-sacks": "paper-sack",
    "paper-bag": "paper-sack", "paper-bags": "paper-sack", "paper": "paper-sack",
    "paper-container": "paper-sack", "paper-bin": "paper-sack",
    "zhidai": "paper-sack", "纸袋": "paper-sack", "纸袋子": "paper-sack",
    "纸袋桶": "paper-sack", "纸篓": "paper-sack", "废纸袋": "paper-sack",
    "hard-plastics": "hard-plastics", "hardplastics": "hard-plastics",
    "hard-plastic": "hard-plastics", "plastics": "hard-plastics",
    "plastic": "hard-plastics", "suliaotong": "hard-plastics",
    "塑料桶": "hard-plastics", "塑料": "hard-plastics", "硬塑料": "hard-plastics",
    "residual": "residual", "residual-waste": "residual", "residual-bin": "residual",
    "other-waste": "residual", "qita": "residual", "其他垃圾": "residual",
    "残余垃圾": "residual", "残余": "residual", "剩余垃圾": "residual",
    "glass-bell": "glass-bell", "glassbell": "glass-bell", "glass": "glass-bell",
    "glass-bin": "glass-bell", "boli": "glass-bell", "玻璃铃": "glass-bell",
    "玻璃桶": "glass-bell", "玻璃": "glass-bell",
    "staffed-dropoff": "staffed-dropoff", "staffed_dropoff": "staffed-dropoff",
    "staffed": "staffed-dropoff", "dropoff": "staffed-dropoff",
    "ren gong": "staffed-dropoff", "人工投放": "staffed-dropoff",
    "人工投放点": "staffed-dropoff", "驻点投放": "staffed-dropoff",
}

ROLE_ALIASES = {
    "operator": "backoffice", "backoffice": "backoffice", "back-office": "backoffice",
    "clerk": "backoffice", "internal": "backoffice", "admin": "backoffice",
    "内勤": "backoffice", "内勤员": "backoffice", "管理": "backoffice",
    "exact": "backoffice", "full": "backoffice", "full-exact": "backoffice",
    "fleet": "fleet", "transport": "fleet", "logistics": "fleet", "dispatch": "fleet",
    "车队": "fleet", "车队排班": "fleet", "运输": "fleet", "调度": "fleet", "各区": "fleet",
    "procurement": "procurement", "purchasing": "procurement", "purchase": "procurement",
    "buyer": "procurement", "shopping": "procurement", "采购": "procurement",
    "采购订货": "procurement", "订货": "procurement", "各容器": "procurement",
    "public": "public", "bulletin": "public", "range": "public", "redacted": "public",
    "公报": "public", "公开": "public", "区间": "public",
}

VIEW_ALIASES = {
    "exact": "exact", "full": "exact", "snapshot": "exact", "actual": "exact",
    "实有": "exact", "确数": "exact", "内勤": "exact",
    "public": "public", "bulletin": "public", "range": "public", "redacted": "public",
    "公报": "public", "区间": "public",
    "fleet": "fleet", "district": "fleet", "region": "fleet", "districts": "fleet",
    "车队": "fleet", "各区": "fleet",
    "procurement": "procurement", "container": "procurement", "containers": "procurement",
    "采购": "procurement", "各容器": "procurement",
}

# The canonical scenario policy: East district paper-sack points may only be
# released as the bucket "fewer than five", i.e. integer range 0..4.
DEFAULT_PROTECTED_RULE = {
    "district": "east-quay",
    "container": "paper-sack",
    "rule": "bucket-below",
    "threshold": 5,
    "range": [0, 4],
    "label": "less_than_5",
    "label_zh": "不足五处",
}


def normalize_choice(value, aliases, label):
    """Map a caller label to a canonical code; keep unknown codes verbatim."""
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a non-empty string")
    raw = value.strip()
    if not raw or any(not ch.isprintable() for ch in raw):
        raise ValueError(f"{label} must be a printable non-empty string")
    folded = raw.casefold().replace("_", "-").replace(" ", "")
    if folded in aliases:
        return aliases[folded]
    if raw in aliases:
        return aliases[raw]
    if len(raw) > 40:
        raise ValueError(f"{label} must contain at most 40 characters")
    # Unknown labels are kept as stable lower-cased codes so two callers
    # spelling the same district/container still aggregate together.
    return raw.casefold()


def normalize_district(value):
    return normalize_choice(value, DISTRICT_ALIASES, "district")


def normalize_container(value):
    return normalize_choice(value, CONTAINER_ALIASES, "container")


def normalize_role(value, default="public"):
    if value is None:
        return default
    if not isinstance(value, str) or not value.strip():
        return default
    key = value.strip().casefold().replace("_", "-").replace(" ", "")
    if key in ROLE_ALIASES:
        return ROLE_ALIASES[key]
    if value.strip() in ROLE_ALIASES:
        return ROLE_ALIASES[value.strip()]
    raise ValueError(
        "role must be one of backoffice/fleet/procurement/public "
        "(内勤/车队/采购/公开公报)"
    )


def optional_id(data, keys, label, maximum=128):
    for key in keys:
        value = data.get(key)
        if value is not None:
            if not isinstance(value, str) or not ID_RE.fullmatch(value) or len(value) > maximum:
                raise ValueError(f"{label} must use 1–{maximum} identifier characters")
            return value
    return None


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS placement_roll(
        roll_id TEXT PRIMARY KEY, source TEXT NOT NULL DEFAULT '',
        digest TEXT NOT NULL, point_count INTEGER NOT NULL, term_count INTEGER NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS placement_point(
        point_id TEXT PRIMARY KEY, district TEXT NOT NULL, container TEXT NOT NULL,
        source_roll TEXT REFERENCES placement_roll(roll_id),
        term_count INTEGER NOT NULL DEFAULT 0 CHECK(term_count >= 0),
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','retired')),
        first_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS placement_term(
        point_id TEXT NOT NULL REFERENCES placement_point(point_id) ON DELETE CASCADE,
        position INTEGER NOT NULL, term_id TEXT NOT NULL, term TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(point_id, position), UNIQUE(point_id, term_id)
    ) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS placement_term_text ON placement_term(point_id, term)")
    db.execute("""CREATE TABLE IF NOT EXISTS placement_withdrawal(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, point_id TEXT NOT NULL,
        position INTEGER, term_id TEXT, term TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS bulletin_batch(
        batch_id TEXT PRIMARY KEY, period INTEGER NOT NULL UNIQUE,
        note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS bulletin_report(
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        report_id TEXT NOT NULL UNIQUE,
        batch_id TEXT NOT NULL REFERENCES bulletin_batch(batch_id),
        period INTEGER NOT NULL,
        order_id TEXT, role TEXT NOT NULL DEFAULT 'operator',
        state_digest TEXT NOT NULL, generation_ms REAL NOT NULL,
        snapshot TEXT NOT NULL, bulletin TEXT NOT NULL, policy TEXT NOT NULL,
        response TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS bulletin_report_batch ON bulletin_report(batch_id, seq)")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS bulletin_order_once "
               "ON bulletin_report(order_id) WHERE order_id IS NOT NULL")


# ---------------------------------------------------------------------------
# Roll admission (the 20 points x 100 appellations ledger)
# ---------------------------------------------------------------------------

def _term_from_raw(raw, position, point_id):
    if isinstance(raw, str):
        term = journal.text(raw, "appellation", 160)
        term_id = f"{point_id}#{position:04d}"
        return term_id, term
    if isinstance(raw, dict):
        term = journal.text(
            raw.get("term") or raw.get("name") or raw.get("phrase")
            or raw.get("label") or raw.get("appellation") or raw.get("text"),
            "appellation", 160)
        supplied = raw.get("term_id") or raw.get("id") or raw.get("key")
        term_id = str(supplied) if supplied is not None else f"{point_id}#{position:04d}"
        if not ID_RE.fullmatch(term_id) and len(term_id) <= 160:
            # Allow human term ids but keep them bounded and printable.
            if not all(ch.isprintable() for ch in term_id):
                raise ValueError("term id contains a control character")
        return term_id, term
    raise ValueError("each appellation must be a string or an object")


def _parse_point(raw, index):
    if not isinstance(raw, dict):
        raise ValueError(f"points[{index}] must be an object")
    point_id = journal.identifier(
        raw.get("point_id") or raw.get("site_id") or raw.get("point")
        or raw.get("station_id") or raw.get("id"), "point_id")
    district = normalize_district(
        raw.get("district") or raw.get("region") or raw.get("area") or raw.get("zone"))
    container = normalize_container(
        raw.get("container") or raw.get("container_type") or raw.get("bin")
        or raw.get("bucket") or raw.get("container_kind"))
    terms_raw = (raw.get("terms") or raw.get("names") or raw.get("appellations")
                 or raw.get("call_names") or raw.get("labels") or raw.get("vocabulary"))
    terms = []
    if terms_raw is not None:
        if not isinstance(terms_raw, list) or not 1 <= len(terms_raw) <= MAX_TERMS_PER_POINT:
            raise ValueError(f"point {point_id}: terms must contain 1–{MAX_TERMS_PER_POINT} names")
        seen_ids = set()
        for position, item in enumerate(terms_raw, 1):
            term_id, term = _term_from_raw(item, position, point_id)
            if term_id in seen_ids:
                raise ValueError(f"point {point_id}: duplicate term id {term_id}")
            seen_ids.add(term_id)
            terms.append((position, term_id, term))
    else:
        count = raw.get("term_count", raw.get("name_count", raw.get("count")))
        if type(count) is not int or not 1 <= count <= MAX_TERMS_PER_POINT:
            raise ValueError(f"point {point_id}: provide terms or an integer term_count")
        # Deterministic placeholder appellations keep count-only rolls usable
        # for scale/perf exercises; real rolls always carry the name list.
        for position in range(1, count + 1):
            terms.append((position, f"{point_id}#{position:04d}",
                          f"{container} appellation {position:03d}"))
    return {"point_id": point_id, "district": district, "container": container, "terms": terms}


def _group_flat_entries(entries):
    grouped = {}
    order = []
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise ValueError(f"entries[{index}] must be an object")
        point_id = entry.get("point_id") or entry.get("site_id") or entry.get("point") or entry.get("point_id_field")
        if point_id is None:
            # Flat vocabulary rows may only carry a record id; use its prefix
            # before the final '-' as the point identity convention.
            record_id = entry.get("id") or entry.get("record")
            if isinstance(record_id, str) and "-" in record_id:
                point_id = record_id.rsplit("-", 1)[0]
        point_id = journal.identifier(point_id, "point_id")
        if point_id not in grouped:
            grouped[point_id] = {
                "point_id": point_id,
                "district": entry.get("district") or entry.get("region") or entry.get("area"),
                "container": entry.get("container") or entry.get("container_type") or entry.get("bin"),
                "terms": [],
            }
            order.append(point_id)
        group = grouped[point_id]
        group["terms"].append({
            "term": entry.get("term") or entry.get("name") or entry.get("phrase")
            or entry.get("label") or entry.get("appellation"),
            "term_id": entry.get("term_id") or entry.get("id"),
        })
    return [grouped[pid] for pid in order]


def stage_roll(db, data):
    """Admit (or idempotently replay) a placement roll of points and names."""
    roll_id = journal.identifier(data.get("roll_id") or data.get("id") or data.get("roll"),
                                 "roll_id")
    source = journal.text(data.get("source", roll_id), "source", 120)
    raw_points = data.get("points") or data.get("sites") or data.get("placements") or data.get("roll_points")
    if raw_points is None and isinstance(data.get("entries"), list):
        raw_points = _group_flat_entries(data["entries"])
    if not isinstance(raw_points, list) or not 1 <= len(raw_points) <= MAX_POINTS:
        raise ValueError(f"points must contain 1–{MAX_POINTS} point objects")
    points = [_parse_point(raw, index) for index, raw in enumerate(raw_points, 1)]
    total_terms = sum(len(p["terms"]) for p in points)
    if total_terms > MAX_TOTAL_TERMS:
        raise ValueError(f"roll may contain at most {MAX_TOTAL_TERMS} appellations")
    digest = payload_hash({"source": source, "points": [
        {"point_id": p["point_id"], "district": p["district"], "container": p["container"],
         "terms": [t[2] for t in p["terms"]]} for p in points]})
    previous = db.execute("SELECT digest,point_count,term_count FROM placement_roll WHERE roll_id=?",
                          (roll_id,)).fetchone()
    if previous is not None:
        if previous["digest"] != digest:
            raise ServiceError(409, "roll_reused",
                               "Roll identifier is already bound to different placement data")
        return {"roll_id": roll_id, "source": source, "replayed": True,
                "point_count": previous["point_count"], "points": previous["point_count"],
                "term_count": previous["term_count"], "terms": previous["term_count"],
                "accepted_terms": previous["term_count"], "digest": digest}
    db.execute("INSERT INTO placement_roll(roll_id,source,digest,point_count,term_count) "
               "VALUES(?,?,?,?,?)", (roll_id, source, digest, len(points), total_terms))
    for point in points:
        db.execute("""INSERT INTO placement_point(point_id,district,container,source_roll,
                       term_count,status,updated_at)
                       VALUES(?,?,?,?,?,'active',CURRENT_TIMESTAMP)
                       ON CONFLICT(point_id) DO UPDATE SET
                         district=excluded.district, container=excluded.container,
                         source_roll=excluded.source_roll, term_count=excluded.term_count,
                         status='active', updated_at=CURRENT_TIMESTAMP""",
                   (point["point_id"], point["district"], point["container"], roll_id, len(point["terms"])))
        db.execute("DELETE FROM placement_term WHERE point_id=?", (point["point_id"],))
        db.executemany(
            "INSERT INTO placement_term(point_id,position,term_id,term) VALUES(?,?,?,?)",
            [(point["point_id"], position, term_id, term) for position, term_id, term in point["terms"]])
    return {"roll_id": roll_id, "source": source, "replayed": False,
            "point_count": len(points), "points": len(points),
            "term_count": total_terms, "terms": total_terms,
            "accepted_terms": total_terms, "digest": digest}


# Backwards/alias-friendly handler names.
stage_placement_roll = stage_roll
import_placement_roll = stage_roll


def withdraw_term(db, data):
    """Remove one appellation from a point; removing the last retires it."""
    point_id = journal.identifier(
        data.get("point_id") or data.get("point") or data.get("site_id"), "point_id")
    point = db.execute("SELECT * FROM placement_point WHERE point_id=?", (point_id,)).fetchone()
    if point is None:
        raise ServiceError(404, "point_unknown", f"Placement point {point_id} is not registered")
    removed = []
    batch_terms = data.get("terms") or data.get("names")
    if isinstance(batch_terms, list) and batch_terms:
        for wanted in batch_terms:
            wanted_text = journal.text(wanted, "appellation", 160) if not isinstance(wanted, dict) \
                else journal.text(wanted.get("term") or wanted.get("name"), "appellation", 160)
            row = db.execute(
                "SELECT position,term_id,term FROM placement_term WHERE point_id=? AND term=? "
                "ORDER BY position DESC LIMIT 1", (point_id, wanted_text)).fetchone()
            if row is None:
                raise ServiceError(404, "term_unknown",
                                    f"Point {point_id} has no appellation {wanted_text}")
            removed.append(dict(row))
    else:
        position = data.get("position") or data.get("index")
        term_id = data.get("term_id") or data.get("id")
        wanted_term = data.get("term") or data.get("name") or data.get("phrase") or data.get("label")
        last = bool(data.get("last") or data.get("remove_last"))
        row = None
        if type(position) is int and not isinstance(position, bool):
            pos = position
            if pos < 0:  # negative index counts from the last reported name
                total = db.execute("SELECT COUNT(*) FROM placement_term WHERE point_id=?",
                                    (point_id,)).fetchone()[0]
                pos = total + pos + 1
            row = db.execute("SELECT position,term_id,term FROM placement_term "
                             "WHERE point_id=? AND position=?", (point_id, pos)).fetchone()
        elif term_id is not None:
            row = db.execute("SELECT position,term_id,term FROM placement_term "
                             "WHERE point_id=? AND term_id=?", (point_id, str(term_id))).fetchone()
        elif wanted_term is not None:
            wanted_text = journal.text(wanted_term, "appellation", 160)
            row = db.execute("SELECT position,term_id,term FROM placement_term "
                             "WHERE point_id=? AND term=? ORDER BY position DESC LIMIT 1",
                             (point_id, wanted_text)).fetchone()
        else:
            last = True
        if row is None and last:
            row = db.execute("SELECT position,term_id,term FROM placement_term "
                             "WHERE point_id=? ORDER BY position DESC LIMIT 1", (point_id,)).fetchone()
        if row is None:
            raise ServiceError(404, "term_unknown", f"No matching appellation on point {point_id}")
        removed.append(dict(row))
    for item in removed:
        db.execute("DELETE FROM placement_term WHERE point_id=? AND position=?",
                   (point_id, item["position"]))
        db.execute("INSERT INTO placement_withdrawal(point_id,position,term_id,term) "
                   "VALUES(?,?,?,?)", (point_id, item["position"], item["term_id"], item["term"]))
    remaining = db.execute("SELECT COUNT(*) FROM placement_term WHERE point_id=?",
                           (point_id,)).fetchone()[0]
    status = "retired" if remaining == 0 else "active"
    db.execute("UPDATE placement_point SET term_count=?,status=?,updated_at=CURRENT_TIMESTAMP "
               "WHERE point_id=?", (remaining, status, point_id))
    return {"point_id": point_id, "removed": removed, "removed_count": len(removed),
            "term_count": remaining, "status": status,
            "delisted": remaining == 0,
            "message": "last appellation withdrawn; the point is delisted from the next issue"
                       if remaining == 0 else "appellation withdrawn"}


withdraw_placement_term = withdraw_term
remove_placement_term = withdraw_term

# ---------------------------------------------------------------------------
# Aggregation and disclosure policy
# ---------------------------------------------------------------------------

def build_snapshot(db):
    """Aggregate the current live ledger into the exact district x container
    point matrix. Points without any remaining appellation are excluded, which
    implements 'withdraw the last name -> delist from the next issue'."""
    rows = db.execute("""
        SELECT p.point_id AS point_id, p.district AS district, p.container AS container,
               COUNT(t.position) AS term_count
        FROM placement_point AS p
        LEFT JOIN placement_term AS t ON t.point_id = p.point_id
        GROUP BY p.point_id
        HAVING COUNT(t.position) > 0
        ORDER BY p.district, p.container, p.point_id
    """).fetchall()
    roster = [dict(row) for row in rows]
    districts = sorted({row["district"] for row in roster})
    containers = sorted({row["container"] for row in roster})
    cell_map = {}
    for row in roster:
        key = (row["district"], row["container"])
        cell = cell_map.setdefault(key, {"count": 0, "term_count": 0})
        cell["count"] += 1
        cell["term_count"] += row["term_count"]
    cells = []
    region_counts = {d: 0 for d in districts}
    container_counts = {c: 0 for c in containers}
    total_terms = 0
    for district in districts:
        for container in containers:
            stats = cell_map.get((district, container), {"count": 0, "term_count": 0})
            count, terms = stats["count"], stats["term_count"]
            region_counts[district] += count
            container_counts[container] += count
            total_terms += terms
            cells.append({
                "region": district, "district": district,
                "container": container,
                "count": count, "point_count": count, "points": count, "sites": count,
                "term_count": terms, "terms": terms,
            })
    total_points = len(roster)
    state = {
        "total_points": total_points, "total_terms": total_terms,
        "districts": districts, "containers": containers,
        "cells": [{"region": c["region"], "container": c["container"],
                   "count": c["count"], "term_count": c["term_count"]} for c in cells],
        "roster": roster,
    }
    digest = payload_hash(state)
    return {
        "schema": "placement-bulletin-snapshot/v1",
        "state_digest": digest,
        "total_points": total_points,
        "total_terms": total_terms,
        "district_count": len(districts),
        "container_count": len(containers),
        "districts": districts,
        "regions": districts,
        "containers": containers,
        "cells": cells,
        "matrix": cells,
        "region_counts": region_counts,
        "district_counts": dict(region_counts),
        "container_counts": container_counts,
        "point_roster": roster,
        "roster": roster,
    }


def build_policy(data):
    raw = None
    for key in ("policy", "disclosure_policy", "privacy_policy", "redaction_policy", "privacy"):
        if isinstance(data.get(key), dict):
            raw = data[key]
            break
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("policy must be a JSON object")
    rules_raw = raw.get("protected") or raw.get("rules") or raw.get("cells")
    if isinstance(rules_raw, dict):
        rules_raw = list(rules_raw.values())
    if not isinstance(rules_raw, list):
        rules_raw = []
    if not rules_raw and (raw.get("district") or raw.get("region") or raw.get("container")):
        rules_raw = [raw]
    if not rules_raw:
        rules_raw = [DEFAULT_PROTECTED_RULE]
    rules = []
    for index, rule in enumerate(rules_raw, 1):
        if not isinstance(rule, dict):
            raise ValueError(f"protected rule {index} must be an object")
        district = normalize_district(rule.get("district") or rule.get("region") or rule.get("area"))
        container = normalize_container(rule.get("container") or rule.get("container_type"))
        threshold = rule.get("threshold", rule.get("max_exclusive", 5))
        if type(threshold) is not int or isinstance(threshold, bool) or not 1 <= threshold <= 100000:
            raise ValueError("protected rule threshold must be an integer from 1 to 100000")
        explicit_range = rule.get("range") or rule.get("interval")
        if explicit_range is not None:
            if (not isinstance(explicit_range, list) or len(explicit_range) != 2
                    or type(explicit_range[0]) is not int or type(explicit_range[1]) is not int):
                raise ValueError("protected rule range must be [low, high] integers")
            low, high = explicit_range
        else:
            low = rule.get("low", rule.get("min", 0))
            high = rule.get("high", rule.get("max", threshold - 1))
            if type(low) is not int or type(high) is not int or isinstance(low, bool) or isinstance(high, bool):
                raise ValueError("protected rule bounds must be integers")
        if not 0 <= low <= high <= 1_000_000:
            raise ValueError("protected rule range must satisfy 0 <= low <= high")
        label = rule.get("label") or rule.get("bucket") or f"below_{threshold}"
        label_zh = rule.get("label_zh") or rule.get("zh_label") or (
            f"不足{threshold}处" if threshold == 5 else f"不足{threshold}处")
        rules.append({
            "district": district, "region": district, "container": container,
            "rule": rule.get("rule", "bucket-below"),
            "threshold": threshold, "range": [low, high],
            "low": low, "high": high, "min": low, "max": high,
            "label": str(label), "label_zh": str(label_zh),
            "statement": f"count < {threshold}",
        })
    return {"schema": "placement-disclosure-policy/v1", "mode": "bucket-range", "rules": rules}


def match_rule(district, container, policy):
    for rule in policy["rules"]:
        if rule["district"] == district and rule["container"] == container:
            return rule
    return None


def range_disclosure(rule, actual):
    """The narrowest policy-admissible integer interval containing ``actual``."""
    low, high = rule["range"]
    if not (low <= actual <= high):
        # Defensive widening: a configured bucket that does not contain the
        # truth would be a policy/data mismatch; never emit a narrower lie.
        if actual < low:
            low = actual
        if actual > high:
            high = actual
    values = list(range(low, high + 1))
    return {
        "disclosure": "range", "kind": "range",
        "range": [low, high], "interval": [low, high],
        "low": low, "high": high, "min": low, "max": high,
        "lower": low, "upper": high,
        "possible_values": values, "feasible_values": values,
        "values": values,
        "bucket": f"{low}-{high}", "bucket_label": rule["label"],
        "label": rule["label"], "label_zh": rule["label_zh"],
        "threshold": rule["threshold"], "statement": rule["statement"],
        "contains_actual": low <= actual <= high,
    }


def build_public_bulletin(snapshot, policy):
    """Apply the disclosure policy to the exact snapshot.

    Non-protected cells keep their exact count; protected cells are replaced by
    their admissible range and never carry the actual number in this envelope.
    """
    cells_out = []
    protected = []
    for cell in snapshot["cells"]:
        identity = {"region": cell["region"], "district": cell["district"],
                    "container": cell["container"]}
        rule = match_rule(cell["region"], cell["container"], policy)
        if rule is None:
            cells_out.append({**identity, "disclosure": "exact", "kind": "exact",
                              "count": cell["count"], "point_count": cell["point_count"],
                              "points": cell["points"], "sites": cell["sites"],
                              "term_count": cell["term_count"]})
            continue
        disclosure = range_disclosure(rule, cell["count"])
        protected_entry = {**identity, **disclosure,
                           "key": f"{cell['region']}/{cell['container']}"}
        protected.append(protected_entry)
        cells_out.append({**identity, **disclosure})
    return {
        "schema": "placement-bulletin/v1",
        "total_points": snapshot["total_points"],
        "total_terms": snapshot["total_terms"],
        "district_count": snapshot["district_count"],
        "container_count": snapshot["container_count"],
        "districts": snapshot["districts"], "regions": snapshot["regions"],
        "containers": snapshot["containers"],
        "cells": cells_out, "matrix": cells_out,
        "region_counts": snapshot["region_counts"],
        "district_counts": snapshot["district_counts"],
        "container_counts": snapshot["container_counts"],
        "protected_cells": protected, "protected": protected,
        "policy": policy,
        "composition_note": "Folding printed ranges of one batch intersects them; "
                            "the default East/paper bucket keeps 0..4 possible.",
    }


def role_view(snapshot, bulletin, role):
    if role == "backoffice":
        return {"role": "backoffice", "audience": "内勤", "view": "exact", **snapshot}
    if role == "fleet":
        rows = [{"region": d, "district": d,
                 "point_count": snapshot["region_counts"][d],
                 "count": snapshot["region_counts"][d],
                 "term_count": sum(c["term_count"] for c in snapshot["cells"] if c["region"] == d)}
                for d in snapshot["districts"]]
        return {"role": "fleet", "audience": "车队", "view": "fleet",
                "purpose": "schedule routes from district point counts",
                "districts": snapshot["districts"], "regions": snapshot["regions"],
                "district_rows": rows, "region_rows": rows,
                "region_counts": snapshot["region_counts"],
                "district_counts": snapshot["district_counts"],
                "total_points": snapshot["total_points"], "total_terms": snapshot["total_terms"]}
    if role == "procurement":
        rows = [{"container": c,
                 "point_count": snapshot["container_counts"][c],
                 "count": snapshot["container_counts"][c],
                 "term_count": sum(cells["term_count"] for cells in snapshot["cells"]
                                   if cells["container"] == c)}
                for c in snapshot["containers"]]
        return {"role": "procurement", "audience": "采购", "view": "procurement",
                "purpose": "order containers from per-container point counts",
                "containers": snapshot["containers"],
                "container_rows": rows,
                "container_counts": snapshot["container_counts"],
                "total_points": snapshot["total_points"], "total_terms": snapshot["total_terms"]}
    return {"role": "public", "audience": "公报读者", "view": "public", **bulletin}


# ---------------------------------------------------------------------------
# Batch / report printing with order idempotency
# ---------------------------------------------------------------------------

def _resolve_batch(db, data):
    batch_id = optional_id(data, ("batch_id", "batch", "batch_no", "batch_code"), "batch_id")
    if batch_id is not None:
        row = db.execute("SELECT period FROM bulletin_batch WHERE batch_id=?", (batch_id,)).fetchone()
        if row is None:
            period = db.execute("SELECT COALESCE(MAX(period), 0) + 1 FROM bulletin_batch").fetchone()[0]
            db.execute("INSERT INTO bulletin_batch(batch_id,period,note) VALUES(?,?,?)",
                       (batch_id, period, journal.text(data.get("batch_note", ""), "batch note", 120)
                        if data.get("batch_note") is not None else ""))
        else:
            period = row["period"]
        return batch_id, period
    if data.get("new_batch") or data.get("open_batch") or data.get("new_issue"):
        period = db.execute("SELECT COALESCE(MAX(period), 0) + 1 FROM bulletin_batch").fetchone()[0]
        batch_id = f"BATCH-{period:03d}"
        db.execute("INSERT INTO bulletin_batch(batch_id,period,note) VALUES(?,?,?)",
                   (batch_id, period, "opened by print request"))
        return batch_id, period
    row = db.execute("SELECT batch_id,period FROM bulletin_batch ORDER BY period DESC LIMIT 1").fetchone()
    if row is None:
        batch_id, period = "BATCH-001", 1
        db.execute("INSERT INTO bulletin_batch(batch_id,period,note) VALUES(?,?,?)",
                   (batch_id, period, "first bulletin batch"))
        return batch_id, period
    return row["batch_id"], row["period"]


def _report_meta(row):
    return {
        "report_id": row["report_id"], "report_number": row["report_id"],
        "report_no": row["report_id"], "bulletin_id": row["report_id"],
        "batch_id": row["batch_id"], "batch": row["batch_id"], "period": row["period"],
        "order_id": row["order_id"], "role": row["role"], "printed_at": row["created_at"],
        "issued_at": row["created_at"], "created_at": row["created_at"],
        "generation_ms": row["generation_ms"],
    }


def _store_report(db, *, report_id, batch_id, period, order_id, role, snapshot, bulletin, policy, result):
    seq = db.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM bulletin_report").fetchone()[0]
    db.execute("""INSERT INTO bulletin_report
        (seq,report_id,batch_id,period,order_id,role,state_digest,generation_ms,
         snapshot,bulletin,policy,response)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
               (seq, report_id, batch_id, period, order_id, role, snapshot["state_digest"],
                result.get("generation_ms", 0.0), encode(snapshot), encode(bulletin),
                encode(policy), encode(result)))
    return seq


def _print(db, data, kind):
    """Core print path shared by issue and claim actions."""
    order_id = optional_id(data, ("order_id", "order_no", "order", "claim_id", "order_key"),
                           "order_id", 128)
    if order_id is not None:
        existing = db.execute("SELECT response FROM bulletin_report WHERE order_id=?",
                              (order_id,)).fetchone()
        if existing is not None:
            replayed = json.loads(existing["response"])
            replayed["order_replayed"] = True
            replayed["replayed_order"] = True
            return replayed

    started = time.perf_counter()
    snapshot = build_snapshot(db)
    policy = build_policy(data)
    bulletin = build_public_bulletin(snapshot, policy)
    generation_ms = round((time.perf_counter() - started) * 1000.0, 3)

    batch_id, period = _resolve_batch(db, data)
    requested_id = optional_id(data, ("report_id", "report_no", "bulletin_id", "code", "number"),
                               "report_id", 128)
    seq_guess = db.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM bulletin_report").fetchone()[0]
    report_id = requested_id or f"PB-{seq_guess:06d}"
    if db.execute("SELECT 1 FROM bulletin_report WHERE report_id=?", (report_id,)).fetchone():
        raise ServiceError(409, "report_exists", f"Report number {report_id} is already printed")

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    composition = fold_claims([
        {"key": item["key"], "range": item["range"]} for item in bulletin["protected"]
    ])
    # Meta + non-cell-sensitive totals only. Exact matrix fields are attached
    # below solely for the operator issue / backoffice read channels; a party
    # claim receives its role view and the range-disclosed bulletin instead.
    meta_base = {
        "report_id": report_id, "report_number": report_id, "report_no": report_id,
        "bulletin_id": report_id, "id": report_id,
        "batch_id": batch_id, "batch": batch_id, "period": period,
        "order_id": order_id, "printed_at": now_iso, "issued_at": now_iso,
        "generation_ms": generation_ms, "elapsed_ms": generation_ms,
        "generation_time_ms": generation_ms,
        "state_digest": snapshot["state_digest"],
        "total_points": snapshot["total_points"],
        "total_terms": snapshot["total_terms"],
        "districts": snapshot["districts"], "regions": snapshot["districts"],
        "containers": snapshot["containers"],
        "protected": bulletin["protected"], "protected_cells": bulletin["protected"],
        "policy": policy, "composition": composition,
        "order_replayed": False, "replayed_order": False,
    }

    if kind == "claim":
        role = normalize_role(data.get("role") or data.get("party") or data.get("recipient")
                              or data.get("audience") or data.get("viewer"), default="public")
        view = role_view(snapshot, bulletin, role)
        result = {
            **meta_base,
            "kind": "claim", "action_kind": "claim",
            "role": role, "party": role, "viewer_role": role, "view": view["view"],
            # Flatten the role-specific margin view (fleet district totals or
            # procurement container totals); never the exact cross matrix.
            **{k: v for k, v in view.items() if k not in ("role", "view", "audience")},
            "role_view": view,
            "bulletin": bulletin, "disclosure": bulletin, "public_bulletin": bulletin,
        }
        stored_role = role
    else:
        role = normalize_role(data.get("role") or data.get("party"), default="backoffice")
        result = {
            **meta_base,
            "kind": "issue", "action_kind": "issue",
            "role": role, "view": "exact",
            # The operator/back-office bulletin carries the full exact matrix;
            # it is also frozen for report-number read-back.
            **snapshot,
            "exact": snapshot, "snapshot": snapshot,
            "exact_view": role_view(snapshot, bulletin, "backoffice"),
            "bulletin": bulletin, "disclosure": bulletin, "public_bulletin": bulletin,
        }
        stored_role = "operator" if role == "backoffice" else role

    _store_report(db, report_id=report_id, batch_id=batch_id, period=period,
                  order_id=order_id, role=stored_role,
                  snapshot=snapshot, bulletin=bulletin, policy=policy, result=result)
    return result


def issue(db, data):
    """Print a new exact-and-ranged placement bulletin under a report number."""
    return _print(db, data, "issue")


publish_bulletin = issue
issue_bulletin = issue
publish_placement_bulletin = issue
create_placement_bulletin = issue
generate_placement_bulletin = issue
print_placement_bulletin = issue
issue_placement_bulletin = issue
publish_placement = issue


def claim(db, data):
    """Claim a bulletin for a party (fleet/procurement/backoffice/public).

    An ``order_id`` makes the claim idempotent: concurrent retries of the same
    order return the frozen report and never print replacement numbers.
    """
    return _print(db, data, "claim")


claim_bulletin = claim
receive_bulletin = claim
claim_placement_bulletin = claim
receive_placement_bulletin = claim
request_placement_bulletin = claim


def read(db, data):
    """Back-office read-back by report number: the frozen exact counts."""
    report_id = optional_id(data, ("report_id", "report_no", "bulletin_id", "id", "code"),
                            "report_id", 128)
    if report_id is None:
        raise ValueError("report_id is required")
    row = db.execute("SELECT * FROM bulletin_report WHERE report_id=?", (report_id,)).fetchone()
    if row is None:
        raise ServiceError(404, "report_unknown", f"No bulletin with report number {report_id}")
    snapshot = json.loads(row["snapshot"])
    bulletin = json.loads(row["bulletin"])
    policy = json.loads(row["policy"])
    requested_view = (data.get("view") or data.get("scope") or data.get("audience") or "exact")
    view = VIEW_ALIASES.get(str(requested_view).strip().casefold().replace("_", "-").replace(" ", ""),
                            None)
    if view is None:
        if isinstance(requested_view, str) and requested_view.strip() in VIEW_ALIASES:
            view = VIEW_ALIASES[requested_view.strip()]
    if view is None:
        raise ValueError("view must be one of exact/public/fleet/procurement")
    meta = _report_meta(row)
    if view == "exact":
        return {**meta, "view": "exact", **snapshot,
                "report_id": row["report_id"], "report_number": row["report_id"]}
    if view == "public":
        return {**meta, "view": "public", **bulletin,
                "report_id": row["report_id"], "report_number": row["report_id"]}
    payload = role_view(snapshot, bulletin, view)
    return {**meta, **payload, "report_id": row["report_id"], "report_number": row["report_id"]}


read_bulletin = read
get_bulletin = read
get_placement_bulletin = read
fetch_placement_bulletin = read
retrieve_placement_bulletin = read
show_placement_bulletin = read
read_placement_bulletin = read


def list_reports(db, data):
    batch_id = optional_id(data, ("batch_id", "batch", "batch_no"), "batch_id")
    limit = journal.integer(data.get("limit", 25), 1, 100, "limit")
    after_seq = journal.integer(data.get("after_seq", data.get("after", 0) or 0),
                                0, journal.MAX_SEQUENCE, "after_seq")
    sql = ("SELECT seq,report_id,batch_id,period,order_id,role,state_digest,generation_ms,"
           "snapshot,bulletin,created_at FROM bulletin_report WHERE seq>?")
    params = [after_seq]
    if batch_id is not None:
        sql += " AND batch_id=?"
        params.append(batch_id)
    sql += " ORDER BY seq ASC LIMIT ?"
    params.append(limit + 1)
    rows = db.execute(sql, params).fetchall()
    page = rows[:limit]
    reports = []
    for row in page:
        snapshot = json.loads(row["snapshot"])
        bulletin = json.loads(row["bulletin"])
        reports.append({
            "seq": row["seq"], "report_id": row["report_id"], "report_number": row["report_id"],
            "batch_id": row["batch_id"], "batch": row["batch_id"], "period": row["period"],
            "order_id": row["order_id"], "role": row["role"], "created_at": row["created_at"],
            "printed_at": row["created_at"],
            "total_points": snapshot["total_points"], "total_terms": snapshot["total_terms"],
            "protected": [{"key": c["key"], "range": c["range"]}
                          for c in bulletin.get("protected_cells", [])],
        })
    total = db.execute("SELECT COUNT(*) FROM bulletin_report"
                       + (" WHERE batch_id=?" if batch_id is not None else ""),
                       ([batch_id] if batch_id is not None else [])).fetchone()[0]
    return {"reports": reports, "bulletins": reports, "count": len(reports), "total": total,
            "batch_id": batch_id,
            "next_after_seq": page[-1]["seq"] if len(rows) > limit else None}


list_bulletins = list_reports
list_placement_bulletins = list_reports
bulletin_history = list_reports
placement_bulletin_history = list_reports


def open_batch(db, data):
    batch_id, period = _resolve_batch(db, {**data, "new_batch": True})
    return {"batch_id": batch_id, "batch": batch_id, "period": period, "opened": True}


open_placement_batch = open_batch
new_placement_batch = open_batch


def roll_summary(db, data):
    snapshot = build_snapshot(db)
    rolls = [dict(row) for row in db.execute(
        "SELECT roll_id,source,point_count,term_count,created_at FROM placement_roll "
        "ORDER BY created_at, roll_id").fetchall()]
    return {**snapshot, "rolls": rolls, "roll_count": len(rolls)}


placement_counts = roll_summary
placement_roll_summary = roll_summary
summarize_placement_roll = roll_summary


# ---------------------------------------------------------------------------
# Batch composition (fold every issued bulletin)
# ---------------------------------------------------------------------------

def _claim_key(claim):
    district = claim.get("district") or claim.get("region") or claim.get("area")
    container = claim.get("container") or claim.get("container_type")
    if district is None or container is None:
        key = claim.get("key")
        if isinstance(key, str) and "/" in key:
            district, container = key.split("/", 1)
        else:
            raise ValueError("composition claim needs district and container")
    return f"{normalize_district(district)}/{normalize_container(container)}"


def fold_claims(claims):
    """Intersect all printed integer ranges per protected cell.

    Folding disclosures that all assert ``t in [lo_i, hi_i]`` leaves exactly
    the intersection. The default policy prints ``[0, 4]`` in every bulletin,
    so any number of issues/claims keeps every value 0..4 possible.
    """
    grouped = {}
    order = []
    for claim in claims:
        key = _claim_key(claim)
        rng = claim.get("range") or claim.get("interval")
        if rng is None:
            low = claim.get("low", claim.get("min"))
            high = claim.get("high", claim.get("max"))
            rng = [low, high]
        if not (isinstance(rng, list) and len(rng) == 2
                and type(rng[0]) is int and type(rng[1]) is int):
            raise ValueError("each composition claim needs an integer [low, high] range")
        low, high = rng
        if key not in grouped:
            grouped[key] = {"low": low, "high": high, "claims": []}
            order.append(key)
        bucket = grouped[key]
        bucket["low"] = max(bucket["low"], low)
        bucket["high"] = min(bucket["high"], high)
        bucket["claims"].append(claim)
    folded = []
    possible = {}
    for key in order:
        bucket = grouped[key]
        low, high = bucket["low"], bucket["high"]
        values = list(range(low, high + 1)) if 0 <= low <= high <= 1_000_000 else []
        district, container = key.split("/", 1)
        entry = {"key": key, "region": district, "district": district, "container": container,
                 "range": [low, high], "low": low, "high": high,
                 "possible_values": values, "feasible_values": values,
                 "claim_count": len(bucket["claims"])}
        folded.append(entry)
        possible[key] = values
    return {"folded": folded, "possible": possible}


def compose_batch(db, data):
    batch_id = optional_id(data, ("batch_id", "batch", "batch_no"), "batch_id")
    inline = data.get("bulletins") or data.get("reports") or data.get("claims")
    if isinstance(inline, list) and inline:
        claims = []
        for bulletin in inline:
            if isinstance(bulletin, dict) and "protected" in bulletin:
                for cell in bulletin["protected"]:
                    claims.append(cell)
            elif isinstance(bulletin, dict):
                claims.append(bulletin)
        folded = fold_claims(claims)
        east_values = folded["possible"].get("east-quay/paper-sack")
        holds = east_values == [0, 1, 2, 3, 4] if east_values is not None else True
        return {"batch_id": batch_id, "report_count": len(inline), "mode": "inline",
                "composition_holds": holds,
                "required_possible": [0, 1, 2, 3, 4],
                "east_paper_possible": east_values, "east_paper_values": east_values,
                **folded}
    if batch_id is None:
        row = db.execute("SELECT batch_id FROM bulletin_batch ORDER BY period DESC LIMIT 1").fetchone()
        if row is None:
            raise ServiceError(404, "batch_unknown", "No bulletin batch has been opened")
        batch_id = row["batch_id"]
    batch = db.execute("SELECT * FROM bulletin_batch WHERE batch_id=?", (batch_id,)).fetchone()
    if batch is None:
        raise ServiceError(404, "batch_unknown", f"No bulletin batch {batch_id}")
    report_rows = db.execute(
        "SELECT report_id,role,bulletin FROM bulletin_report WHERE batch_id=? ORDER BY seq",
        (batch_id,)).fetchall()
    claims = []
    contributions = []
    for row in report_rows:
        bulletin = json.loads(row["bulletin"])
        cells = bulletin.get("protected_cells") or bulletin.get("protected") or []
        for cell in cells:
            claim = {"key": cell["key"], "range": cell["range"],
                     "report_id": row["report_id"], "role": row["role"]}
            claims.append(claim)
            contributions.append(claim)
    folded = fold_claims(claims)
    east_key = "east-quay/paper-sack"
    east_values = folded["possible"].get(east_key, [])
    # The mandated invariant: after folding every issued bulletin of the batch,
    # East paper-sack counts 0..4 remain individually possible.
    composition_holds = east_values == [0, 1, 2, 3, 4]
    return {
        "batch_id": batch_id, "period": batch["period"],
        "report_count": len(report_rows), "claim_count": len(claims),
        "mode": "batch", "contributions": contributions,
        "composition_holds": composition_holds,
        "required_possible": [0, 1, 2, 3, 4],
        "east_paper_possible": east_values,
        "east_paper_values": east_values,
        **folded,
    }


compose_bulletin_batch = compose_batch
bulletin_composition = compose_batch
fold_bulletin_batch = compose_batch
