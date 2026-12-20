"""Slide Atlas inventory: find local PowerPoint decks, copy in-scope ones into the
content-addressed store (CAS), and write an evidence-bearing inventory.

Safety rules:
- Online-only (dataless) cloud placeholders are never read: the SF_DATALESS
  flag is checked from stat() (which does not download) right before reading.
- Originals are only read, never written, renamed or opened in an editor.
- Every location of every file is recorded, with the filesystem dates observed.

Where it looks: every .pptx/.ppsx Spotlight knows of, plus Desktop, Documents and
Downloads; or only the folders in SLIDE_ATLAS_ROOTS. The data folder, the app
folder and SLIDE_ATLAS_EXCLUDE are skipped (see settings.py).

Usage: python3 -I inventory.py --data DATA_DIR [--since 2024-12-20]
(Every local deck by default; --since limits to decks whose last-saved stamp, or file date
when there is none, is on or after a date.
--all is accepted for compatibility and means the default.)
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import settings  # noqa: E402
from xml.etree import ElementTree as ET

SF_DATALESS = 0x40000000
EXTS = (".pptx", ".ppsx")
HOME = Path.home()
EXCLUDE_PARTS = (
    "/.Trash/", "/Library/Containers/", "/Library/Group Containers/",
    "/Library/Caches/", "/Library/Application Support/", ".app/Contents/",
    "/private/tmp/", "/private/var/", "/node_modules/",
)


def location_class(p: str) -> str:
    if "/Library/CloudStorage/GoogleDrive-" in p:
        return "Google Drive"
    if "/Library/Mobile Documents/com~apple~CloudDocs" in p:
        return "iCloud Drive"
    m = re.search(r"/Library/Mobile Documents/[^/]*?~([^/~]+)/", p)
    if m:
        return f"iCloud Drive ({m.group(1)} app folder)"
    m = re.search(r"/Library/CloudStorage/(OneDrive[^/]*)", p)
    if m:
        return m.group(1)
    if "/Library/CloudStorage/Dropbox" in p:
        return "Dropbox"
    for d in ("Desktop", "Documents", "Downloads"):
        if p.startswith(str(HOME / d) + "/"):
            return f"Mac {d}"
    return "Mac other"


def _same(p: str) -> str:
    return unicodedata.normalize("NFC", os.path.realpath(p)).casefold()


def _date(s: str) -> str:
    try:
        datetime.fromisoformat(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s!r} is not a date; use YYYY-MM-DD, for example 2024-01-01")
    return s


def discover(skip: list[Path]) -> list[str]:
    found: set[str] = set()
    if settings.ROOTS:
        tops = [t for t in settings.ROOTS if t.is_dir()]
        for t in settings.ROOTS:
            if not t.is_dir():
                print(f"Warning: SLIDE_ATLAS_ROOTS folder not found: {t}", file=sys.stderr)
        if not tops:
            sys.exit("None of the SLIDE_ATLAS_ROOTS folders exist, so there is nothing to search.")
    else:
        q = " || ".join(f"kMDItemFSName == '*{e}'c" for e in EXTS)
        out = subprocess.run(["mdfind", q], capture_output=True, text=True, check=False).stdout
        found.update(l for l in out.splitlines() if l.strip())
        tops = [HOME / d for d in ("Desktop", "Documents", "Downloads")]
    # macOS volumes ignore case and hand out decomposed å/ä/ö, so compare both ways the same.
    skip_prefixes = tuple(_same(str(s)) + "/" for s in skip)
    for top in tops:
        for root, dirs, files in os.walk(top):
            dirs[:] = [x for x in dirs if not x.startswith(".")]
            for f in files:
                if f.lower().endswith(EXTS):
                    found.add(os.path.join(root, f))
    keep = []
    for p in sorted(found):
        name = os.path.basename(p)
        if name.startswith("~$") or name.startswith("._"):
            continue
        # System and temporary folders are skipped when searching everywhere, not in folders you chose.
        if (not settings.ROOTS and any(x in p for x in EXCLUDE_PARTS)
                and "/Library/CloudStorage/" not in p and "/Library/Mobile Documents/" not in p):
            continue
        if "/.Trash/" in p or (_same(p) + "/").startswith(skip_prefixes):
            continue
        keep.append(p)
    return keep


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def doc_props(data: bytes) -> dict:
    props: dict = {}
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        if data[:8] == bytes.fromhex("d0cf11e0a1b11ae1"):
            return {"_error": "not readable: password-protected, or an old binary PowerPoint file with a .pptx name"}
        if data[:4] == b"book":
            return {"_error": "not a deck: a macOS alias (shortcut) file with a .pptx name"}
        return {"_error": "not readable: not a valid PowerPoint package"}
    for part in ("docProps/core.xml", "docProps/app.xml"):
        try:
            root = ET.fromstring(z.read(part))
        except (KeyError, ET.ParseError):
            continue
        for el in root:
            if len(el) == 0 and el.text and el.text.strip():
                props[el.tag.split("}")[-1]] = el.text.strip()
    return props


def parse_w3c(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
        return datetime(int(m[1]), int(m[2]), int(m[3]), tzinfo=timezone.utc) if m else None


def process(p: str, cas: Path, since: datetime | None) -> dict:
    rec: dict = {"path": p, "name": os.path.basename(p), "location": location_class(p)}
    try:
        st = os.stat(p)
    except OSError as e:
        rec.update(status="error", reason=f"stat: {e}")
        return rec
    rec.update(size=st.st_size, mtime=iso(st.st_mtime), birthtime=iso(getattr(st, "st_birthtime", None)))
    if st.st_flags & SF_DATALESS:
        rec.update(status="skipped", reason="online-only placeholder (not downloaded); never read")
        return rec
    if st.st_size == 0:
        rec.update(status="skipped", reason="empty file")
        return rec
    # Re-check right before reading so we never trigger a download.
    if os.stat(p).st_flags & SF_DATALESS:
        rec.update(status="skipped", reason="became online-only before read")
        return rec
    with open(p, "rb") as fh:
        data = fh.read()
    sha = hashlib.sha256(data).hexdigest()
    props = doc_props(data)
    rec.update(sha256=sha, docprops=props)
    modified = parse_w3c(props.get("modified"))
    if modified and modified.year < 1990:
        modified = None
    basis = ("docProps.modified", modified) if modified else ("file mtime", datetime.fromtimestamp(st.st_mtime, tz=timezone.utc))
    rec["scope_date_basis"] = basis[0]
    rec["scope_date"] = basis[1].isoformat(timespec="seconds")
    if "_error" in props:
        rec.update(status="skipped", reason=props["_error"])
        return rec
    if since and basis[1] < since:
        rec.update(status="out_of_window", reason=f"{basis[0]} {basis[1].date()} before {since.date()}")
        return rec
    dest = cas / sha[:2] / f"{sha}.pptx"
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(f".tmp{os.getpid()}-{threading.get_ident()}")
        tmp.write_bytes(data)
        os.chmod(tmp, 0o444)
        os.replace(tmp, dest)
    rec.update(status="in_scope", cas_path=str(dest))
    return rec


def block_cloud_downloads() -> bool:
    """Ask macOS to refuse, for this process, any read that would download an
    online-only (dataless) file. The SF_DATALESS check stays as the first
    guard; this closes the gap between that check and the read."""
    try:
        import ctypes
        libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        # IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES=3, IOPOL_SCOPE_PROCESS=0,
        # IOPOL_MATERIALIZE_DATALESS_FILES_OFF=1
        return libc.setiopolicy_np(3, 0, 1) == 0
    except Exception:
        return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--since", default=None, type=_date, help="only decks last saved (or file-dated) on or after this date")
    ap.add_argument("--all", action="store_true", help="every local deck (the default)")
    a = ap.parse_args()
    if sys.platform != "darwin":
        sys.exit("Slide Atlas runs on macOS only: it finds decks with Spotlight and reads macOS file flags.")
    data = Path(a.data).expanduser().absolute()
    cas = data / "cas"
    window = None if (a.all or not a.since) else a.since
    since = datetime.fromisoformat(window).replace(tzinfo=timezone.utc) if window else None
    guarded = block_cloud_downloads()
    t0 = time.time()
    paths = discover([data, Path(__file__).resolve().parent.parent, *settings.EXCLUDE])
    for x in settings.EXCLUDE:
        if not x.exists():
            print(f"Warning: SLIDE_ATLAS_EXCLUDE folder not found: {x}", file=sys.stderr)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    n = 1
    while True:  # two runs in the same second get -2, -3 ...
        run = data / "runs" / (f"{stamp}-inventory" if n == 1 else f"{stamp}-{n}-inventory")
        try:
            run.mkdir(parents=True)
            break
        except FileExistsError:
            n += 1
    with ThreadPoolExecutor(max_workers=8) as ex:
        recs = list(ex.map(lambda p: process(p, cas, since), paths))
    with open(run / "inventory.jsonl", "w") as fh:
        for r in recs:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    uniq: dict[str, str] = {}
    for r in recs:
        if r.get("status") == "in_scope":
            uniq.setdefault(r["sha256"], r["cas_path"])
    with open(run / "manifest.jsonl", "w") as fh:
        for sha, cp in sorted(uniq.items()):
            fh.write(json.dumps({"sha256": sha, "path": cp}) + "\n")
    counts: dict[str, int] = {}
    for r in recs:
        counts[r.get("status", "?")] = counts.get(r.get("status", "?"), 0) + 1
    summary = {
        "run": run.name, "since": window, "candidates": len(paths),
        "roots": [str(p) for p in settings.ROOTS], "excluded": [str(p) for p in settings.EXCLUDE],
        "os_download_guard": guarded,
        "by_status": counts, "unique_in_scope": len(uniq),
        "cas_bytes": sum(os.path.getsize(p) for p in uniq.values()),
        "seconds": round(time.time() - t0, 1),
    }
    (run / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    print(run)


if __name__ == "__main__":
    sys.exit(main())
