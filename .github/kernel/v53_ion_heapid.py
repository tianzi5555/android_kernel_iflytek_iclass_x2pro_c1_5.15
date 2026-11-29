#!/usr/bin/env python3
"""v53 (reverted in v60): keep the 5.15 ION carveout heap bitmask ABI.

5.15 drivers/staging/android/ion/ion.c:ion_assign_heap_id() expects heap->id
to be a BITMASK (`1 << heap_data->id`), extracts `id_bit = __ffs(heap->id)`,
requires `start_bit(1) <= id_bit <= end_bit(8)`, and overwrites
`heap->id = id_bit`.  Passing the raw index (1, 2, 3, 4) caused
`__ffs(1)=0` and `__ffs(3)=0 < start_bit(1)` -> -EINVAL in log_041,
completely dropping `carveout_mm` (id=1) and `carveout_fb` (id=3).
"""
import sys
from pathlib import Path


def ensure_bitmask(root: Path):
    p = root / "drivers/staging/android/ion/sprd/sprd_ion.c"
    if not p.is_file():
        raise SystemExit(f"[MISS] {p}")
    src = p.read_bytes()
    target = b"\tcarveout_heap->heap.id = 1 << heap_data->id;"
    old_bad = b"\tcarveout_heap->heap.id = heap_data->id;"
    if target in src:
        print("[SKIP] sprd_ion.c already uses 1 << heap_data->id bitmask")
        return
    if src.count(old_bad) != 1:
        raise SystemExit(f"[WARN] sprd_ion.c pattern count = {src.count(old_bad)}")
    p.write_bytes(src.replace(old_bad, target, 1))
    print("[OK] sprd_ion.c restored 1 << heap_data->id bitmask")


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "linux")
    ensure_bitmask(root)
    print("v53/v60 ion heap-id bitmask verified")


if __name__ == "__main__":
    main()
