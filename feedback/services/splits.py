"""Single place that locates and checks the development / held-out evaluation splits.

Location (settings.EVALUATION["SPLITS_DIR"], env EVAL_SPLITS_DIR):
  * set      -> exactly that directory. If it or a split file is missing, SplitError: an explicitly
                configured location never silently falls back to another one.
  * not set  -> data/eval/ when it holds split files (the author's local copy, or a copy made by
                following the README); otherwise the published data/spotifycares_public/eval/, so a
                clean checkout works without copying. The chosen source is recorded in every manifest.

Readers open only the file they need: selecting development-split messages never opens the held-out file.
`official_manifest` is the gate for official evaluation and official held-out jobs: both files present and
non-empty, no duplicate ids, no overlap, the official sizes (200 held-out / 50 development) and the same id
sets as the published splits. Small synthetic cohorts are supported deliberately by passing `custom=True`;
their reports are marked non-official.
"""
from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings

FILES = {"dev": "dev_examples.csv", "eval": "eval_sample.csv"}
OFFICIAL_SIZES = {"dev": 50, "eval": 200}
LOCAL_DIR = Path("data") / "eval"
PUBLISHED_DIR = Path("data") / "spotifycares_public" / "eval"


class SplitError(ValueError):
    pass


@dataclass(frozen=True)
class SplitLocation:
    directory: Path
    source: str  # configured | local | published | none


def _base() -> Path:
    return Path(settings.BASE_DIR)


def location() -> SplitLocation:
    configured = (getattr(settings, "EVALUATION", {}) or {}).get("SPLITS_DIR", "")
    if configured:
        path = Path(configured)
        path = path if path.is_absolute() else _base() / path
        if not path.is_dir():
            raise SplitError(f"EVAL_SPLITS_DIR={configured} does not exist (no fallback for a configured path).")
        return SplitLocation(path, "configured")
    local = _base() / LOCAL_DIR
    if any((local / f).exists() for f in FILES.values()):
        return SplitLocation(local, "local")
    published = _base() / PUBLISHED_DIR
    if any((published / f).exists() for f in FILES.values()):
        return SplitLocation(published, "published")
    return SplitLocation(local, "none")


def path(kind: str) -> Path:
    return location().directory / FILES[kind]


def rows(kind: str, *, required: bool = False) -> list[dict]:
    """Rows of one split file. A missing file is [] unless `required` (or the location was configured)."""
    loc = location()
    p = loc.directory / FILES[kind]
    if not p.exists():
        if required or loc.source in ("configured", "local"):
            raise SplitError(f"Split file {p} is missing ({loc.source} split location).")
        return []
    with p.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if "tweet_id" not in (reader.fieldnames or []):
            raise SplitError(f"{p} has no tweet_id column.")
        out = list(reader)
    for n, r in enumerate(out, start=2):
        if not (r.get("tweet_id") or "").strip().isdigit():
            raise SplitError(f"{p} line {n}: tweet_id is not an integer.")
    return out


def ids(kind: str, *, required: bool = False) -> list[int]:
    """Ids in file order (duplicates kept so that validation can report them)."""
    return [int(r["tweet_id"]) for r in rows(kind, required=required)]


def ids_digest(values) -> str:
    """Order-independent fingerprint of an id set (sha256 of the sorted, comma-joined ids)."""
    return hashlib.sha256(",".join(str(i) for i in sorted(set(values))).encode()).hexdigest()


def file_manifest(kind: str, *, required: bool = True) -> dict:
    p = path(kind)
    values = ids(kind, required=required)
    return {"path": _display(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None,
            "count": len(values), "unique": len(set(values)), "ids_sha256": ids_digest(values) if values else None}


def published_ids(kind: str) -> list[int]:
    p = _base() / PUBLISHED_DIR / FILES[kind]
    if not p.exists():
        return []
    with p.open(newline="", encoding="utf-8") as f:
        return [int(r["tweet_id"]) for r in csv.DictReader(f)]


def _display(p: Path) -> str:
    try:
        return p.resolve().relative_to(_base().resolve()).as_posix()
    except ValueError:
        return str(p)


def official_manifest(*, custom: bool = False) -> dict:
    """Validate both splits for official use and describe them. Raises SplitError with every problem found."""
    loc = location()
    problems, files, sets = [], {}, {}
    for kind in FILES:
        try:
            files[kind] = file_manifest(kind, required=True)
        except SplitError as exc:
            problems.append(str(exc))
            continue
        values = ids(kind, required=True)
        sets[kind] = set(values)
        if not values:
            problems.append(f"{FILES[kind]} is empty.")
        if len(values) != len(set(values)):
            problems.append(f"{FILES[kind]} contains {len(values) - len(set(values))} duplicate id(s).")
        if not custom and len(set(values)) != OFFICIAL_SIZES[kind]:
            problems.append(f"{FILES[kind]} has {len(set(values))} ids; the official cohort has "
                            f"{OFFICIAL_SIZES[kind]}.")
        if not custom and set(values) != set(published_ids(kind)):
            problems.append(f"{FILES[kind]} ids differ from the published split {PUBLISHED_DIR.as_posix()}.")
    overlap = sets.get("dev", set()) & sets.get("eval", set())
    if overlap:
        problems.append(f"{len(overlap)} id(s) are in both the development and the held-out split.")
    if problems:
        raise SplitError("Split integrity check failed: " + " ".join(problems))
    return {"source": loc.source, "directory": _display(loc.directory), "official": not custom,
            "files": files, "overlap_ids": 0}
