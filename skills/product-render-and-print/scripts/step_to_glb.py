"""Convert STEP/STP (B-rep CAD) to GLB with OpenCASCADE via `cascadio` (trimesh org).

Blender 5.2 has no native STEP importer, so tessellate first, then import the GLB.

Run (no install needed, uv fetches pinned wheels into its cache):
    uv run --no-project --python 3.11 --with cascadio==0.1.1 --with numpy==2.3.4 \
        python step_to_glb.py in.step out.glb [--tol 0.05] [--angular 0.3]

--tol      linear deflection in model units (mm for most STEP files). Smaller = finer mesh.
           0.01-0.02 hero renders, 0.05 default, 0.2 quick previews.
--angular  angular deflection in radians (0.1 fine, 0.3 default, 0.5 coarse).
Output GLB keeps one node per STEP solid/part with names and colours from the STEP file.
"""
import argparse
import os
import sys

import cascadio


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--tol", type=float, default=0.05)
    ap.add_argument("--angular", type=float, default=0.3)
    a = ap.parse_args()
    if not os.path.isfile(a.input):
        print("missing input:", a.input, file=sys.stderr)
        return 2
    cascadio.step_to_glb(a.input, a.output, tol_linear=a.tol, tol_angular=a.angular,
                         tol_relative=False, merge_primitives=True, use_parallel=True)
    size = os.path.getsize(a.output) if os.path.exists(a.output) else 0
    print("GLB", a.output, size, "bytes")
    return 0 if size > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
