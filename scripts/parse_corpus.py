"""S12: parser ki mazbooti. Ek folder ki saari asli emails parse karke ginti deta hai.

    python scripts/parse_corpus.py data/corpus
    python scripts/parse_corpus.py data/corpus --limit 200 --show-partial 5

Pass line (Development Plan S12): kam az kam 200 emails, crash = 0.
Attachments ek temporary folder mein jati hain aur aakhir mein mita di jati hain.
Corpus repo mein nahi jata (data/ gitignore mein hai).
"""

import argparse
import statistics
import sys
import tempfile
import time
import traceback
from collections import Counter
from pathlib import Path

from mailonix.gateway.parser import parse_email

SKIP_NAMES = {"cmds", ".gitkeep", "readme", "readme.html"}


def email_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file() and p.name.lower() not in SKIP_NAMES)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=Path)
    ap.add_argument("--limit", type=int, default=0, help="sirf pehli N emails (0 = sab)")
    ap.add_argument("--show-partial", type=int, default=3, help="kitni partial emails ke naam dikhane hain")
    args = ap.parse_args()

    files = email_files(args.folder)
    if args.limit:
        files = files[: args.limit]
    if not files:
        print(f"{args.folder} mein koi file nahi mili")
        return 2

    status, defects, times, crashes, partial = Counter(), Counter(), [], [], []
    with tempfile.TemporaryDirectory() as tmp:
        for path in files:
            raw = path.read_bytes()
            start = time.perf_counter()
            try:
                e = parse_email(raw, raw_path=str(path), attachments_dir=Path(tmp))
            except Exception:
                crashes.append((path, traceback.format_exc(limit=3)))
                continue
            finally:
                times.append((time.perf_counter() - start) * 1000)
            status[e.parse_status.value] += 1
            defects.update(d.split(":")[0] for d in e.parse_defects)
            if e.parse_status.value != "ok":
                partial.append((path, e.parse_status.value, e.parse_defects[:3]))

    total = len(files)
    times.sort()
    p95 = times[int(0.95 * (len(times) - 1))] if times else 0
    print(f"Emails: {total}")
    print(f"  ok           {status['ok']}")
    print(f"  partial      {status['partial']}")
    print(f"  raw_fallback {status['raw_fallback']}")
    print(f"  CRASH        {len(crashes)}")
    print(f"Waqt per email: median {statistics.median(times):.1f} ms, p95 {p95:.1f} ms, max {max(times):.1f} ms")
    if defects:
        print("Sab se aam defects:", ", ".join(f"{d} ({n})" for d, n in defects.most_common(6)))
    for path, st, ds in partial[: args.show_partial]:
        print(f"  {st}: {path.name}  {list(ds)}")
    for path, tb in crashes:
        print(f"\nCRASH: {path}\n{tb}")

    passed = total >= 200 and not crashes
    print(f"\nS12: {'PASS' if passed else 'FAIL'} (zaroorat: kam az kam 200 emails aur 0 crash)")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
