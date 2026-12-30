from __future__ import annotations

import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "2")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")
os.environ.setdefault("CT2_CUDA_ALLOCATOR", "cuda_malloc_async")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from app.entry import main

if __name__ == "__main__":
    raise SystemExit(main())
