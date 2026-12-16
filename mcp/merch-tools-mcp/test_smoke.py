#!/usr/bin/env python3
"""
Automated end-to-end stdio MCP smoke test for merch-tools-mcp.
Tests JSON-RPC initialize -> notifications/initialized -> tools/list -> live tools/call
for all 7 tools without opening any GUI windows.
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image

PYTHON_EXE = os.environ.get("PYTHON_EXE", sys.executable)
SERVER_SCRIPT = Path(__file__).resolve().parent / "server.py"
WORKSPACE_ROOT = Path(os.environ.get("MERCH_WORKSPACE_ROOT", ".")).resolve()

EXPECTED_TOOLS = {
    "merch_search_assets",
    "merch_list_palettes",
    "merch_export_palette",
    "merch_generate_dieline_svg",
    "merch_preflight_check",
    "merch_build_moodboard",
    "merch_open_in_csp",
}


class StdioMcpClient:
    def __init__(self, python_exe: str, server_script: Path) -> None:
        self.proc = subprocess.Popen(
            [python_exe, str(server_script)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._req_id = 0

    def send(self, msg: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def recv(self) -> dict:
        assert self.proc.stdout is not None
        while True:
            line = self.proc.stdout.readline()
            if not line:
                err = self.proc.stderr.read() if self.proc.stderr else ""
                raise RuntimeError(f"MCP server closed stdout unexpectedly. stderr:\n{err}")
            line = line.strip()
            if not line:
                continue
            return json.loads(line)

    def request(self, method: str, params: dict | None = None) -> dict:
        self._req_id += 1
        req = {"jsonrpc": "2.0", "id": self._req_id, "method": method}
        if params is not None:
            req["params"] = params
        self.send(req)
        while True:
            resp = self.recv()
            if resp.get("id") == self._req_id:
                if "error" in resp:
                    raise RuntimeError(f"JSON-RPC error for {method}: {resp['error']}")
                return resp["result"]

    def call_tool(self, name: str, arguments: dict) -> dict:
        res = self.request("tools/call", {"name": name, "arguments": arguments})
        assert not res.get("isError"), f"Tool {name} returned isError=True: {res}"
        content = res.get("content", [])
        assert content and content[0].get("type") == "text", f"Unexpected content for {name}: {res}"
        return json.loads(content[0]["text"])

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(timeout=5)


def main() -> int:
    client = StdioMcpClient(PYTHON_EXE, SERVER_SCRIPT)
    try:
        # 1. MCP Handshake
        init = client.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "merch-tools-smoke", "version": "1.0.0"},
            },
        )
        print(f"[PASS] initialize -> server={init.get('serverInfo')}")
        client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        # 2. tools/list
        tools_res = client.request("tools/list")
        tool_names = {t["name"] for t in tools_res.get("tools", [])}
        missing = EXPECTED_TOOLS - tool_names
        assert not missing, f"Missing tools: {missing}"
        print(f"[PASS] tools/list -> {len(tool_names)} tools registered: {sorted(tool_names)}")

        # 3. merch_search_assets
        search = client.call_tool(
            "merch_search_assets",
            {"year": "2025", "min_resolution": 600, "exclude_low_res": True, "limit": 10},
        )
        assert search.get("ok") is True, f"merch_search_assets failed: {search}"
        assert search["total_indexed"] >= 300, f"Unexpected indexed count: {search['total_indexed']}"
        assert search["returned"] > 0, "Expected at least one 2025 high-res asset"
        print(
            f"[PASS] merch_search_assets -> indexed={search['total_indexed']}, "
            f"matches={search['total_matches']}, sample={search['results'][0]['relative_path']}"
        )

        # 4. merch_list_palettes
        pal_list = client.call_tool("merch_list_palettes", {"include_swatches": False})
        assert pal_list.get("ok") is True and pal_list["palette_count"] >= 6, f"Bad palettes: {pal_list}"
        print(
            f"[PASS] merch_list_palettes -> {pal_list['palette_count']} palettes, "
            f"source={pal_list['source']}"
        )

        with tempfile.TemporaryDirectory(prefix="merch_tools_smoke_") as tmp:
            tmp_dir = Path(tmp)

            # 5. merch_export_palette (all 4 formats)
            for fmt, ext in (("aco", "aco"), ("gpl", "gpl"), ("css", "css"), ("w3c", "json")):
                out_p = tmp_dir / f"test_fusion.{ext}"
                exp = client.call_tool(
                    "merch_export_palette",
                    {"palette_name": "robomaster_gsr_fusion", "format": fmt, "output_path": str(out_p)},
                )
                assert exp.get("ok") is True and out_p.exists() and out_p.stat().st_size > 0
                if fmt == "aco":
                    raw = out_p.read_bytes()
                    v1, c1 = struct.unpack(">HH", raw[:4])
                    assert v1 == 1 and c1 == exp["swatch_count"]
                elif fmt == "w3c":
                    parsed = json.loads(out_p.read_text(encoding="utf-8"))
                    assert "color" in parsed
            print("[PASS] merch_export_palette -> exported & validated .aco, .gpl, .css, W3C .json")

            # 6. merch_generate_dieline_svg
            svg_out = tmp_dir / "badge_58mm_test.svg"
            dieline = client.call_tool(
                "merch_generate_dieline_svg",
                {"preset": "badge_58mm", "output_path": str(svg_out)},
            )
            assert dieline.get("ok") is True and svg_out.exists()
            root = ET.fromstring(svg_out.read_text(encoding="utf-8"))
            assert root.attrib["width"] == "70mm" and root.attrib["height"] == "70mm"
            print(f"[PASS] merch_generate_dieline_svg -> {svg_out.name} ({root.attrib['width']}x{root.attrib['height']})")

            # 7. merch_preflight_check (synthetic 300 DPI badge PNG + real PSD)
            badge_png = tmp_dir / "badge_300dpi.png"
            img = Image.new("RGB", (827, 827), (38, 161, 151))
            img.save(badge_png, format="PNG", dpi=(300, 300))
            pf_png = client.call_tool(
                "merch_preflight_check",
                {"file_path": str(badge_png), "preset": "badge_58mm"},
            )
            assert pf_png.get("ok") is True and pf_png["status"] == "PASS", f"Expected PASS: {pf_png}"
            print(f"[PASS] merch_preflight_check (PNG) -> status={pf_png['status']}, eff_dpi={pf_png['metrics']['effective_dpi']}")

            psd_candidates = list((WORKSPACE_ROOT / "03_PS_Layered_Costumes").glob("*.psd"))
            if psd_candidates:
                pf_psd = client.call_tool(
                    "merch_preflight_check",
                    {"file_path": str(psd_candidates[0]), "min_dpi": 72},
                )
                assert pf_psd.get("ok") is True and pf_psd["metrics"]["width_px"] > 0
                print(
                    f"[PASS] merch_preflight_check (PSD) -> {psd_candidates[0].name} "
                    f"{pf_psd['metrics']['width_px']}x{pf_psd['metrics']['height_px']} "
                    f"mode={pf_psd['metrics']['color_mode']} dpi={pf_psd['metrics']['embedded_dpi']}"
                )

            # 8. merch_build_moodboard
            sample_imgs = [
                r["full_path"]
                for r in search["results"]
                if str(r.get("extension", "")).lower() in (".jpg", ".jpeg", ".png")
            ][:4]
            assert sample_imgs, "Need sample JPG/PNG images for moodboard test"
            mb_out = tmp_dir / "moodboard_smoke.png"
            mb = client.call_tool(
                "merch_build_moodboard",
                {
                    "image_paths": sample_imgs,
                    "output_path": str(mb_out),
                    "title": "Smoke Test Moodboard",
                    "palette_name": "robomaster_gsr_fusion",
                    "columns": 2,
                },
            )
            assert mb.get("ok") is True and mb_out.exists() and mb["images_included"] == len(sample_imgs)
            with Image.open(mb_out) as chk:
                assert chk.width > 500 and chk.height > 400
            print(f"[PASS] merch_build_moodboard -> {mb['canvas_px']} px, {mb['swatch_count']} swatches")

        # 9. merch_open_in_csp (check_only=True)
        csp = client.call_tool("merch_open_in_csp", {"check_only": True})
        assert csp.get("ok") is True and csp.get("csp_installed") is True
        print(f"[PASS] merch_open_in_csp (check_only) -> {csp['clip_studio_paint_exe']}")

        print("\nALL MERCH-TOOLS-MCP SMOKE TESTS PASSED!")
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
