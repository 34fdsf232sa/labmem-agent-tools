---
name: colab-auto-build
description: Offload heavy compilation (C++/CMake, CUDA, ROS, Python wheels, PyTorch extensions, cross-builds) and GPU compute or RL training to Google Colab via Chrome CDP, stream live port-8765 visualizations, and retrieve verified artifacts locally. Use when local hardware lacks GPU/RAM/Linux toolchain or when driving Colab notebooks end-to-end.
---

# Colab Auto-Build

Automates remote compilation, GPU compute, and RL runs on Google Colab through the local `web-access` Chrome CDP proxy (`http://localhost:3456`).

## Workflow

Execute these steps in order; complete each step's checkable criterion before advancing.

### 1. Package the Job into a Colab Notebook

Generate a self-contained `nbformat 4.5` `.ipynb` with unbuffered logging, `GIT_LFS_SKIP_SMUDGE=1`, explicit exit-code checks, and `artifacts.tar.gz` + `SHA256SUMS.txt` packaging:

```bash
python scripts/make_colab_build_nb.py \
  --title "My Build" \
  --repo-url "https://github.com/org/repo" \
  --setup-cmd "pip install -e ." \
  --build-cmd "cmake -B build && cmake --build build -j" \
  --artifact-glob "build/*.so,dist/*.whl" \
  --out /tmp/colab_build.ipynb
```

- Pass `--local-dir <path>` instead of `--repo-url` to embed a local source tarball directly inside the notebook.
- Pass `--with-live-viz` to embed a zero-CDN port-8765 status/GPU dashboard via `google.colab.output.serve_kernel_port_as_iframe`.
- Run `python scripts/make_colab_build_nb.py --help` for all flags.

**Done when**: Target `.ipynb` exists, parses as valid JSON (`nbformat` 4.5), and every code cell passes `ast.parse`.

### 2. Connect to Local Chrome via CDP Proxy

Verify Node 22+ and ensure the `web-access` CDP proxy is connected to Chrome:

```bash
node ~/.agents/skills/web-access/scripts/check-deps.mjs --browser chrome
node scripts/colab_cdp_helper.mjs status
```

Create a new background tab rather than reusing the user's existing tabs.

**Done when**: `colab_cdp_helper.mjs status` returns `connected: true` from `http://localhost:3456/health`.

### 3. Upload Notebook & Select Runtime

Open Colab and upload the generated `.ipynb`:

```bash
node scripts/colab_cdp_helper.mjs open-colab
node scripts/colab_cdp_helper.mjs upload-nb --file /abs/path/to/colab_build.ipynb --target <TARGET_ID>
```

Select the minimal runtime that fits the job:
- **CPU / High-RAM**: Pure C++/CMake, Python wheels, or Linux cross-builds (preserves GPU Compute Units).
- **GPU (T4 / L4 / A100 / H100)**: CUDA kernels, PyTorch C++/CUDA extensions, or RL training.

If Google sign-in or a reCAPTCHA (`"I'm not a robot"` / `"你還在使用電腦嗎？"`) appears, pause immediately and ask the user to complete it in Chrome; resume only after user confirmation.

Consult [`references/colab-cdp-recipes.md`](references/colab-cdp-recipes.md) for Colab upload selectors, `/setFiles` usage, runtime dialog switching, and CU-tier notes.

**Done when**: Notebook is open in the Colab tab, runtime is connected with the intended CPU/GPU tier, and no auth/CAPTCHA gate is blocking.

### 4. Execute Cells & Stream Logs

Run cells sequentially (`Hardware Check` -> `Fetch & Setup` -> optional `Live Viz` -> `Build / Compute` -> `Package & Download`) and monitor progress:

```bash
node scripts/colab_cdp_helper.mjs read-outputs --target <TARGET_ID>
node scripts/colab_cdp_helper.mjs screenshot --target <TARGET_ID> --out /tmp/colab_run.png
```

On compile or dependency errors:
1. Read the full failing cell traceback via `read-outputs`.
2. Patch the build/setup command or source locally, regenerate the `.ipynb` (Step 1), re-upload or update the failing cell, and re-run until exit code `0`.

**Done when**: All build/compute cells finish with exit code `0` and the packaging cell prints `artifacts.tar.gz` size and `SHA256SUMS.txt`.

### 5. Retrieve & Verify Artifacts Locally

Locate the downloaded `artifacts.tar.gz` in the browser download folder (or Google Drive if `--drive-dir` was set), extract it into the local workspace, and verify integrity:

```bash
tar -tzf ~/Downloads/artifacts.tar.gz
tar -xzf ~/Downloads/artifacts.tar.gz -C <LOCAL_OUT_DIR>
sha256sum -c <LOCAL_OUT_DIR>/SHA256SUMS.txt
```

Close only the temporary Colab tab you opened (`GET http://localhost:3456/close?target=<TARGET_ID>`) once artifacts are verified, leaving user tabs and the CDP proxy running.

**Done when**: Every expected artifact is present in `<LOCAL_OUT_DIR>` and passes `SHA256SUMS.txt` verification.
