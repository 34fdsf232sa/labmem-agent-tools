# Colab CDP Recipes & Pitfalls

Reference material for `colab-auto-build`, consulted when driving Google Colab through the `web-access` CDP Proxy (`http://localhost:3456`).

## 1. Pre-flight & Tab Discipline

- Ensure the proxy is alive and pinned to Chrome before issuing tab requests:
  ```bash
  node ~/.agents/skills/web-access/scripts/check-deps.mjs --browser chrome
  ```
- Create new background tabs with `POST /new` (`--data-raw 'https://colab.research.google.com/'`) rather than mutating existing user tabs.
- Close only tabs you created (`GET /close?target=<TARGET_ID>`) after retrieving artifacts; leave long-running training tabs open if the user is monitoring them, and leave the CDP proxy running so Chrome retains debugging authorization.

## 2. Uploading `.ipynb` via `/setFiles`

Colab mounts a hidden `<input type="file">` inside its Upload Notebook dialog.

1. Open the Upload Notebook dialog (`#file-menu-button` -> menu item matching `Upload notebook` / `上傳筆記本`, then switch to the `Upload` / `上傳` tab if not already active).
2. Set the local absolute path directly via CDP `DOM.setFileInputFiles`:
   ```bash
   curl -s -X POST "http://localhost:3456/setFiles?target=<TARGET_ID>" \
     -H "Content-Type: application/json" \
     -d '{"selector":"input[type=file]","files":["C:/path/to/job.ipynb"]}'
   ```
3. Dispatch a bubbling `change` event on `input[type="file"]` if Colab does not immediately navigate into the uploaded notebook.
4. **Fallback when upload dialog is blocked**: Open `https://colab.research.google.com/#create=true` and paste/populate cells via Monaco/Colab editor eval from a cell JSON manifest.

## 3. Runtime Selection & Compute Unit Strategy

Open `Runtime -> Change runtime type` (`#runtime-menu-button`) and choose the weakest runtime that satisfies the workload:

| Workload | Recommended Runtime | Reason |
|---|---|---|
| C++/CMake, Rust, Python pure/C-ext wheels, Linux cross-builds | CPU (or CPU High-RAM) | Consumes zero GPU Compute Units |
| CUDA kernels, PyTorch C++/CUDA extensions, MuJoCo/Isaac/RL training | T4 / L4 / A100 / H100 (prefer High-RAM) | Enables NVCC/CUDA and fast rollout throughput |

### Google One AI Family-Account Behavior

- A Google One AI family-member account can display `0 Compute Units` on `https://colab.research.google.com/signup` even when family AI benefits are active on `https://one.google.com/benefits`.
- Under `0 Compute Units`, `A100`, `H100`, `L4`, and `G4` remain locked/greyed out while `Tesla T4` is selectable. Scale `--num-envs` / `--threads` / `--minibatch` conservatively when landing on a 2-vCPU T4 instance (e.g., `num_envs=128, threads=2, minibatch=1024`).

## 4. Live Visualization via `serve_kernel_port_as_iframe`

Embed dashboards directly inside Colab output cells instead of relying on external tunnels:

```python
from google.colab import output
output.serve_kernel_port_as_iframe(8765, height=720)
```

Implementation rules for port-8765 servers inside Colab:
- Bind `127.0.0.1:8765` with Python stdlib `ThreadingHTTPServer` (`allow_reuse_address = True`) and `pkill -f` any prior instance before launch.
- Serve self-contained HTML5 + inline JS/CSS with **zero external CDN scripts or fonts** so Colab's iframe proxy loads instantaneously.
- Poll `/api/state` every 2 seconds.
- Launch long-running training/build subprocesses with `subprocess.Popen(..., start_new_session=True)` writing to a log file (`/content/build.log` or `runs/.../train.log`) so the notebook stays non-blocking while the iframe updates live.

## 5. Artifact Packaging & Retrieval

1. Always emit `SHA256SUMS.txt` alongside `artifacts.tar.gz`:
   - `make_colab_build_nb.py` computes SHA256 hashes for every file matched by `--artifact-glob` and bundles `SHA256SUMS.txt` inside `/content/artifacts.tar.gz`.
2. Download triggers:
   - `google.colab.files.download('/content/artifacts.tar.gz')` saves to Chrome's default download folder.
   - For multi-hundred-MB artifacts or unattended runs, pass `--drive-dir /content/drive/MyDrive/<job>` after mounting Drive (`drive.mount('/content/drive')`) as a durable backup.
3. Verify locally after download with `tar -tzf`, `tar -xzf`, and `sha256sum -c SHA256SUMS.txt`.

## 6. Known Pitfalls

- **reCAPTCHA / Sign-in Gates**: Connecting a GPU runtime frequently triggers `"I'm not a robot"` / `"你還在使用電腦嗎？"` or Google account re-auth. Pause execution and ask the user to solve/sign in directly in Chrome; never automate CAPTCHA solving or bypasses.
- **`GIT_LFS_SKIP_SMUDGE=1`**: Repositories with large `.stl` / `.bin` / dataset LFS pointers stall or exhaust Colab disk during `git clone`. Export `GIT_LFS_SKIP_SMUDGE=1` before cloning when LFS blobs are unnecessary for the build.
- **`MUJOCO_GL=egl` (Headless Offscreen Rendering)**: Colab kernels have no X11 `DISPLAY`. Set `MUJOCO_GL=egl` on GPU runtimes (falling back to `osmesa` on CPU-only hosts) and guard `mujoco.Renderer` calls in `try/except` so preview failures never crash training or the viz server.
- **Output Buffering & Thread Oversubscription**: Always run Python jobs with `PYTHONUNBUFFERED=1` (`python -u`) and pin `OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1` so logs stream in real time and parallel rollouts do not thrash 2-vCPU Colab VMs.
