#!/usr/bin/env python3
"""Generate an nbformat 4.5 Google Colab notebook for remote builds and GPU jobs."""

from __future__ import annotations

import argparse
import ast
import base64
import io
import json
import os
import sys
import tarfile
from pathlib import Path
from textwrap import dedent

DEFAULT_EXCLUDES = {
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    "build",
    "dist",
    ".mypy_cache",
    ".pytest_cache",
}


def make_markdown_cell(text: str) -> dict:
    return {
        "cell_type": "markdown",
        "metadata": {},
        "source": [line + "\n" for line in text.rstrip("\n").splitlines()],
    }


def make_code_cell(code: str, cell_id: str) -> dict:
    clean = dedent(code).strip()
    ast.parse(clean)
    lines = clean.splitlines()
    source = [line + "\n" for line in lines[:-1]] + ([lines[-1]] if lines else [])
    return {
        "cell_type": "code",
        "execution_count": None,
        "id": cell_id,
        "metadata": {},
        "outputs": [],
        "source": source,
    }


def pack_local_dir_b64(local_dir: Path) -> tuple[str, int]:
    """Archive a local directory as gzipped tar and return (base64_str, file_count)."""
    if not local_dir.is_dir():
        raise FileNotFoundError(f"--local-dir does not exist or is not a directory: {local_dir}")

    buf = io.BytesIO()
    file_count = 0

    def _filter(tarinfo: tarfile.TarInfo) -> tarfile.TarInfo | None:
        parts = Path(tarinfo.name).parts
        if any(p in DEFAULT_EXCLUDES for p in parts):
            return None
        return tarinfo

    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for entry in sorted(local_dir.iterdir()):
            if entry.name in DEFAULT_EXCLUDES:
                continue
            tf.add(entry, arcname=entry.name, filter=_filter)
        file_count = sum(1 for m in tf.getmembers() if m.isfile())

    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return encoded, file_count


def build_hardware_cell() -> str:
    return """
    import os, platform, shutil, subprocess

    print("Python:", platform.python_version(), "| Machine:", platform.machine())
    print("CPUs:", os.cpu_count())
    for cmd in [["free", "-h"], ["df", "-h", "/content"]]:
        if shutil.which(cmd[0]):
            print("==>", " ".join(cmd))
            print(subprocess.run(cmd, text=True, capture_output=True).stdout.strip())

    if shutil.which("nvidia-smi"):
        smi = subprocess.run(["nvidia-smi"], text=True, capture_output=True)
        print("==> nvidia-smi (rc=%d)" % smi.returncode)
        print((smi.stdout or smi.stderr).strip())
    else:
        print("No GPU / nvidia-smi found (CPU runtime).")

    try:
        import torch
        print("PyTorch:", torch.__version__, "| CUDA available:", torch.cuda.is_available())
        if torch.cuda.is_available():
            print("GPU:", torch.cuda.get_device_name(0))
    except ImportError:
        print("PyTorch not installed in this runtime.")
    """


def build_fetch_and_setup_cell(
    repo_url: str | None,
    branch: str | None,
    local_b64: str | None,
    setup_cmd: str | None,
) -> str:
    lines = [
        "import base64, io, os, shutil, subprocess, sys, tarfile",
        "from pathlib import Path",
        "",
        "os.environ.update({",
        "    'GIT_LFS_SKIP_SMUDGE': '1',",
        "    'PYTHONUNBUFFERED': '1',",
        "    'OPENBLAS_NUM_THREADS': '1',",
        "    'OMP_NUM_THREADS': '1',",
        "})",
        "",
        "WORKDIR = Path('/content/workspace')",
        "",
        "def run_stream(cmd: str, cwd: Path) -> None:",
        "    print(f'==> [{cwd}] {cmd}', flush=True)",
        "    proc = subprocess.Popen(",
        "        ['bash', '-lc', cmd],",
        "        cwd=str(cwd),",
        "        stdout=subprocess.PIPE,",
        "        stderr=subprocess.STDOUT,",
        "        text=True,",
        "        bufsize=1,",
        "    )",
        "    assert proc.stdout is not None",
        "    for line in proc.stdout:",
        "        sys.stdout.write(line)",
        "        sys.stdout.flush()",
        "    rc = proc.wait()",
        "    if rc != 0:",
        "        raise RuntimeError(f'Command failed with exit code {rc}: {cmd}')",
        "",
    ]

    if repo_url:
        branch_flag = f"--branch {json.dumps(branch)} " if branch else ""
        lines += [
            f"REPO_URL = {json.dumps(repo_url)}",
            "if WORKDIR.exists():",
            "    shutil.rmtree(WORKDIR)",
            f"run_stream(f'git clone --depth 1 {branch_flag}{{REPO_URL}} {{WORKDIR}}', Path('/content'))",
        ]
    elif local_b64 is not None:
        lines += [
            f"PAYLOAD_B64 = {json.dumps(local_b64)}",
            "if WORKDIR.exists():",
            "    shutil.rmtree(WORKDIR)",
            "WORKDIR.mkdir(parents=True, exist_ok=True)",
            "raw = base64.b64decode(PAYLOAD_B64)",
            "with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as tf:",
            "    tf.extractall(WORKDIR)",
            "print(f'Extracted local payload into {WORKDIR} ({len(raw)} bytes)', flush=True)",
        ]
    else:
        lines += [
            "WORKDIR.mkdir(parents=True, exist_ok=True)",
            "print(f'Initialized clean workspace: {WORKDIR}', flush=True)",
        ]

    if setup_cmd:
        lines += [
            "",
            f"SETUP_CMD = {json.dumps(setup_cmd)}",
            "run_stream(SETUP_CMD, WORKDIR)",
        ]

    return "\n".join(lines)


def build_live_viz_cell(title: str) -> str:
    server_script = dedent(f"""
    import json
    import os
    import shutil
    import subprocess
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path

    LOG_PATH = Path('/content/build.log')
    STATUS_PATH = Path('/content/build_status.json')
    TITLE = {json.dumps(title)}

    HTML_PAGE = '''<!doctype html>
    <html lang="en">
    <head>
    <meta charset="utf-8" />
    <title>Colab Auto-Build Live Monitor</title>
    <style>
      body {{ background:#0d1117; color:#e6edf3; font-family:ui-monospace,SFMono-Regular,Consolas,monospace; margin:0; padding:16px; }}
      .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:10px; margin-bottom:14px; }}
      .card {{ background:#161b22; border:1px solid #30363d; border-radius:8px; padding:10px 12px; }}
      .label {{ color:#8b949e; font-size:12px; }}
      .val {{ font-size:18px; font-weight:600; margin-top:4px; }}
      pre {{ background:#090c10; border:1px solid #30363d; border-radius:8px; padding:12px; height:420px; overflow:auto; font-size:12px; line-height:1.4; white-space:pre-wrap; }}
    </style>
    </head>
    <body>
      <h2 id="title" style="margin:0 0 12px 0;">Colab Auto-Build</h2>
      <div class="grid">
        <div class="card"><div class="label">Status</div><div class="val" id="status">idle</div></div>
        <div class="card"><div class="label">Elapsed</div><div class="val" id="elapsed">0s</div></div>
        <div class="card"><div class="label">Exit Code</div><div class="val" id="rc">-</div></div>
        <div class="card"><div class="label">GPU</div><div class="val" id="gpu">n/a</div></div>
      </div>
      <pre id="log">Waiting for build output...</pre>
      <script>
        async function refresh() {{
          try {{
            const r = await fetch('/api/state');
            const d = await r.json();
            document.getElementById('title').textContent = d.title;
            document.getElementById('status').textContent = d.status;
            document.getElementById('elapsed').textContent = d.elapsed_s + 's';
            document.getElementById('rc').textContent = d.returncode === null ? '-' : d.returncode;
            document.getElementById('gpu').textContent = d.gpu || 'CPU';
            const pre = document.getElementById('log');
            pre.textContent = d.log_tail || 'Waiting for build output...';
            pre.scrollTop = pre.scrollHeight;
          }} catch (e) {{}}
        }}
        refresh();
        setInterval(refresh, 2000);
      </script>
    </body>
    </html>'''

    def read_gpu() -> str:
        if not shutil.which('nvidia-smi'):
            return 'CPU'
        r = subprocess.run(
            ['nvidia-smi', '--query-gpu=name,utilization.gpu,memory.used,memory.total', '--format=csv,noheader,nounits'],
            text=True, capture_output=True
        )
        return r.stdout.strip().splitlines()[0] if r.returncode == 0 and r.stdout.strip() else 'CPU'

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return
        def do_GET(self):
            if self.path == '/' or self.path.startswith('/?'):
                body = HTML_PAGE.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == '/api/state':
                st = {{'status': 'idle', 'elapsed_s': 0, 'returncode': None}}
                if STATUS_PATH.exists():
                    try:
                        st = json.loads(STATUS_PATH.read_text(encoding='utf-8'))
                    except Exception:
                        pass
                tail = ''
                if LOG_PATH.exists():
                    lines = LOG_PATH.read_text(encoding='utf-8', errors='replace').splitlines()
                    tail = '\\n'.join(lines[-120:])
                payload = json.dumps({{
                    'title': TITLE,
                    'status': st.get('status', 'idle'),
                    'elapsed_s': round(st.get('elapsed_s', 0), 1),
                    'returncode': st.get('returncode'),
                    'gpu': read_gpu(),
                    'log_tail': tail,
                }}).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_response(404)
                self.end_headers()

    class ReusableServer(ThreadingHTTPServer):
        allow_reuse_address = True

    if __name__ == '__main__':
        ReusableServer(('127.0.0.1', 8765), Handler).serve_forever()
    """).strip()

    return "\n".join([
        "import subprocess, sys, time, urllib.request",
        "from pathlib import Path",
        "",
        f"SERVER_SRC = {json.dumps(server_script)}",
        "Path('/content/live_viz_server.py').write_text(SERVER_SRC, encoding='utf-8')",
        "subprocess.run(['pkill', '-f', '/content/live_viz_server.py'], capture_output=True)",
        "subprocess.Popen([sys.executable, '-u', '/content/live_viz_server.py'], start_new_session=True)",
        "for _ in range(20):",
        "    try:",
        "        with urllib.request.urlopen('http://127.0.0.1:8765/api/state', timeout=1) as resp:",
        "            if resp.status == 200:",
        "                print('Live viz server healthy on http://127.0.0.1:8765')",
        "                break",
        "    except Exception:",
        "        time.sleep(0.25)",
        "try:",
        "    from google.colab import output",
        "    output.serve_kernel_port_as_iframe(8765, height=620)",
        "except ImportError:",
        "    print('Not inside google.colab; open http://127.0.0.1:8765 manually.')",
    ])


def build_exec_cell(build_cmd: str) -> str:
    return "\n".join([
        "import json, os, subprocess, sys, time",
        "from pathlib import Path",
        "",
        "WORKDIR = Path('/content/workspace')",
        "LOG_PATH = Path('/content/build.log')",
        "STATUS_PATH = Path('/content/build_status.json')",
        f"BUILD_CMD = {json.dumps(build_cmd)}",
        "",
        "os.environ['PYTHONUNBUFFERED'] = '1'",
        "os.environ['GIT_LFS_SKIP_SMUDGE'] = '1'",
        "",
        "t0 = time.time()",
        "STATUS_PATH.write_text(json.dumps({'status': 'running', 'elapsed_s': 0, 'returncode': None}))",
        "proc = subprocess.Popen(",
        "    ['bash', '-lc', BUILD_CMD],",
        "    cwd=str(WORKDIR),",
        "    stdout=subprocess.PIPE,",
        "    stderr=subprocess.STDOUT,",
        "    text=True,",
        "    bufsize=1,",
        ")",
        "assert proc.stdout is not None",
        "with LOG_PATH.open('w', encoding='utf-8') as logf:",
        "    for line in proc.stdout:",
        "        sys.stdout.write(line)",
        "        sys.stdout.flush()",
        "        logf.write(line)",
        "        logf.flush()",
        "        STATUS_PATH.write_text(json.dumps({'status': 'running', 'elapsed_s': time.time() - t0, 'returncode': None}))",
        "",
        "rc = proc.wait()",
        "elapsed = time.time() - t0",
        "STATUS_PATH.write_text(json.dumps({'status': 'done' if rc == 0 else 'failed', 'elapsed_s': elapsed, 'returncode': rc}))",
        "print(f'==> Build finished in {elapsed:.1f}s with exit code {rc}', flush=True)",
        "if rc != 0:",
        "    raise RuntimeError(f'Build failed (exit code {rc}). See /content/build.log')",
    ])


def build_artifact_cell(artifact_glob: str, drive_dir: str | None) -> str:
    globs = [g.strip() for g in artifact_glob.split(",") if g.strip()]
    return "\n".join([
        "import hashlib, shutil, tarfile",
        "from pathlib import Path",
        "",
        "WORKDIR = Path('/content/workspace')",
        f"PATTERNS = {json.dumps(globs)}",
        f"DRIVE_DIR = {json.dumps(drive_dir)}",
        "ARCHIVE = Path('/content/artifacts.tar.gz')",
        "SUMS = Path('/content/SHA256SUMS.txt')",
        "",
        "matched = []",
        "seen = set()",
        "for pat in PATTERNS:",
        "    for p in sorted(WORKDIR.glob(pat)):",
        "        if p.is_file() and p not in seen:",
        "            seen.add(p)",
        "            matched.append(p)",
        "",
        "if not matched:",
        "    raise FileNotFoundError(f'No artifacts matched patterns {PATTERNS} under {WORKDIR}')",
        "",
        "sum_lines = []",
        "for p in matched:",
        "    rel = p.relative_to(WORKDIR).as_posix()",
        "    digest = hashlib.sha256(p.read_bytes()).hexdigest()",
        "    sum_lines.append(f'{digest}  {rel}')",
        "SUMS.write_text('\\n'.join(sum_lines) + '\\n', encoding='utf-8')",
        "",
        "with tarfile.open(ARCHIVE, 'w:gz') as tf:",
        "    tf.add(SUMS, arcname='SHA256SUMS.txt')",
        "    for p in matched:",
        "        tf.add(p, arcname=p.relative_to(WORKDIR).as_posix())",
        "",
        "archive_sha = hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()",
        "print(f'Packed {len(matched)} file(s) -> {ARCHIVE} ({ARCHIVE.stat().st_size} bytes)')",
        "print(f'Archive SHA256: {archive_sha}')",
        "print(SUMS.read_text(encoding='utf-8'))",
        "",
        "if DRIVE_DIR:",
        "    dest_dir = Path(DRIVE_DIR)",
        "    dest_dir.mkdir(parents=True, exist_ok=True)",
        "    shutil.copy2(ARCHIVE, dest_dir / ARCHIVE.name)",
        "    shutil.copy2(SUMS, dest_dir / SUMS.name)",
        "    print(f'Copied artifacts to {dest_dir}')",
        "",
        "try:",
        "    from google.colab import files",
        "    files.download(str(ARCHIVE))",
        "except ImportError:",
        "    print('Not inside google.colab; retrieve', ARCHIVE, 'manually.')",
    ])


def generate_notebook(args: argparse.Namespace) -> dict:
    if args.repo_url and args.local_dir:
        raise ValueError("Specify either --repo-url or --local-dir, not both.")

    local_b64 = None
    source_desc = "clean workspace"
    if args.local_dir:
        local_b64, count = pack_local_dir_b64(Path(args.local_dir).resolve())
        source_desc = f"embedded local archive ({count} files from `{args.local_dir}`)"
    elif args.repo_url:
        source_desc = f"git clone (`{args.repo_url}`)"

    cells = [
        make_markdown_cell(
            f"# {args.title}\n\n"
            f"- Source: {source_desc}\n"
            f"- Build command: `{args.build_cmd}`\n"
            f"- Artifact glob: `{args.artifact_glob}`"
        ),
        make_code_cell(build_hardware_cell(), "colab-auto-build-hw"),
        make_code_cell(
            build_fetch_and_setup_cell(args.repo_url, args.branch, local_b64, args.setup_cmd),
            "colab-auto-build-setup",
        ),
    ]

    if args.with_live_viz:
        cells.append(make_code_cell(build_live_viz_cell(args.title), "colab-auto-build-viz"))

    cells.append(make_code_cell(build_exec_cell(args.build_cmd), "colab-auto-build-exec"))
    cells.append(
        make_code_cell(
            build_artifact_cell(args.artifact_glob, args.drive_dir),
            "colab-auto-build-artifacts",
        )
    )

    return {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "kernelspec": {
                "display_name": "Python 3",
                "language": "python",
                "name": "python3",
            },
            "language_info": {
                "name": "python",
                "version": "3.11.0",
            },
            "colab": {
                "provenance": [],
            },
        },
        "cells": cells,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate an nbformat 4.5 Google Colab notebook for remote builds and GPU jobs."
    )
    parser.add_argument("--title", default="Colab Auto-Build", help="Notebook title")
    parser.add_argument("--repo-url", help="Git repository URL to shallow-clone (GIT_LFS_SKIP_SMUDGE=1)")
    parser.add_argument("--branch", help="Optional git branch or tag to clone")
    parser.add_argument("--local-dir", help="Local directory to embed as a base64 tar.gz payload")
    parser.add_argument("--setup-cmd", help="Optional setup command executed before build")
    parser.add_argument("--build-cmd", required=True, help="Main build or GPU compute command")
    parser.add_argument(
        "--artifact-glob",
        default="build/*,dist/*",
        help="Comma-separated glob pattern(s) relative to workspace for artifacts.tar.gz",
    )
    parser.add_argument(
        "--with-live-viz",
        action="store_true",
        help="Embed a port-8765 live build/GPU monitor iframe cell",
    )
    parser.add_argument("--drive-dir", help="Optional mounted Google Drive target directory for artifacts")
    parser.add_argument("--out", required=True, help="Output .ipynb path")
    return parser.parse_args(argv)


def main() -> int:
    args = parse_args()
    nb = generate_notebook(args)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(nb, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {out_path} ({len(nb['cells'])} cells)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
