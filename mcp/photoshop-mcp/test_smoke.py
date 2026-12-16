"""
Automated Smoke Test for Adobe Photoshop 2025 Local MCP Server
==============================================================
Validates:
1. MCP stdio JSON-RPC protocol (`initialize`, `notifications/initialized`, `tools/list`)
2. Live Adobe Photoshop 2025 COM tool execution across the full tool surface
   (status, fonts, create doc, shapes, layer styles, UTF-8 Chinese text at 300 DPI,
   layer management, Smart Object place & replace, .aco swatch load, export PNG,
   save PSD, QA check, and custom JSX escape hatch).

Usage:
    C:\Python314\python.exe <path/to/labmem-agent-tools>/mcp/photoshop-mcp/test_smoke.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

SERVER_PATH = Path(__file__).resolve().parent / "server.py"
_aco_env = os.environ.get("ACO_TEST_PATH", "").strip()
ACO_TEST_PATH = Path(_aco_env) if _aco_env else (
    Path(os.environ.get("MERCH_PREP_DIR", ".")) / "RoboMaster_GSR_Master.aco"
)

EXPECTED_TOOLS = {
    "ps_status",
    "ps_list_fonts",
    "ps_list_documents",
    "ps_get_document_info",
    "ps_create_document",
    "ps_open_document",
    "ps_save_document",
    "ps_export_image",
    "ps_manage_layer",
    "ps_place_image",
    "ps_replace_smart_object",
    "ps_add_text_layer",
    "ps_add_shape_layer",
    "ps_apply_layer_style",
    "ps_load_swatches",
    "ps_create_merch_template",
    "ps_run_jsx",
    "ps_qa_check",
}


class StdioMCPClient:
    """Minimal synchronous JSON-RPC 2.0 client over stdio (newline-delimited JSON)."""

    def __init__(self, cmd: list[str]) -> None:
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._next_id = 1

    def send(self, obj: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        self.send(payload)
        assert self.proc.stdout is not None
        while True:
            line = self.proc.stdout.readline()
            if not line:
                err = self.proc.stderr.read() if self.proc.stderr else ""
                raise RuntimeError(f"MCP server exited prematurely while waiting for {method}. stderr:\n{err}")
            line = line.strip()
            if not line:
                continue
            msg = json.loads(line)
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"JSON-RPC error on {method}: {msg['error']}")
                return msg["result"]

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        res = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        if res.get("isError"):
            raise RuntimeError(f"Tool {name} returned isError=True: {res}")
        content = res.get("content", [])
        text = "".join(c.get("text", "") for c in content if c.get("type") == "text")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {"raw_text": text}

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def _make_sample_png(path: Path, color: tuple[int, int, int], label: str) -> None:
    im = Image.new("RGBA", (256, 256), (*color, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([16, 16, 240, 240], outline=(255, 255, 255, 255), width=8)
    draw.text((40, 110), label, fill=(255, 255, 255, 255))
    im.save(path, "PNG")


def main() -> int:
    t_start = time.time()
    print(f"[1/4] Launching MCP stdio server: {sys.executable} {SERVER_PATH}")
    client = StdioMCPClient([sys.executable, str(SERVER_PATH)])

    try:
        # 1. MCP Protocol Handshake
        init_res = client.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "ps-mcp-smoke-test", "version": "1.0.0"},
            },
        )
        server_info = init_res.get("serverInfo", {})
        print(f"  OK initialize -> server={server_info}")
        client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        tools_res = client.request("tools/list")
        registered = {t["name"] for t in tools_res.get("tools", [])}
        missing = EXPECTED_TOOLS - registered
        if missing:
            raise AssertionError(f"Missing expected tools: {sorted(missing)}")
        print(f"  OK tools/list -> {len(registered)} tools registered: {sorted(registered)}")

        # 2. Live Photoshop COM Status & Fonts
        print("[2/4] Testing live Photoshop 2025 connection & font search...")
        st = client.call_tool("ps_status", {"launch_if_needed": True})
        assert st.get("ok") and st.get("running"), f"ps_status failed: {st}"
        print(f"  OK ps_status -> PS {st.get('version')}, open_docs={st.get('open_documents_count')}")

        fonts = client.call_tool("ps_list_fonts", {"query": "NotoSansSC", "limit": 10})
        assert fonts.get("ok") and fonts["data"]["returned"] > 0, f"ps_list_fonts failed: {fonts}"
        print(f"  OK ps_list_fonts -> {fonts['data']['returned']} NotoSansSC fonts (total {fonts['data']['total_installed']})")

        # 3. Full Document / Layer / Shape / Style / UTF-8 Text / Smart Object / Swatch / QA Pipeline
        print("[3/4] Running full Photoshop 2025 editing + UTF-8 Chinese text + Smart Object + QA pipeline...")
        with tempfile.TemporaryDirectory(prefix="psmcp_smoke_") as tmpdir:
            tmp = Path(tmpdir)
            img1 = tmp / "art_v1.png"
            img2 = tmp / "art_v2.png"
            out_psd = tmp / "smoke_test.psd"
            out_png = tmp / "smoke_test.png"
            _make_sample_png(img1, (38, 161, 151), "V1")
            _make_sample_png(img2, (252, 3, 110), "V2")

            doc_res = client.call_tool(
                "ps_create_document",
                {
                    "name": "PS_MCP_SmokeTest",
                    "width_mm": 80.0,
                    "height_mm": 80.0,
                    "dpi": 300.0,
                    "color_mode": "RGB",
                    "bleed_mm": 3.0,
                    "safe_margin_mm": 5.0,
                },
            )
            assert doc_res.get("ok"), f"ps_create_document failed: {doc_res}"
            w_px = doc_res["data"]["width_px"]
            h_px = doc_res["data"]["height_px"]
            safe_px = doc_res["data"]["safe_inset_px"]
            print(f"  OK ps_create_document -> {w_px}x{h_px} px @ {doc_res['data']['dpi']} DPI (safe={safe_px}px)")

            # Shape layers (solid + stroke-only)
            sh1 = client.call_tool(
                "ps_add_shape_layer",
                {
                    "name": "BG_Card",
                    "shape_type": "rounded_rect",
                    "x": 0,
                    "y": 0,
                    "width": w_px,
                    "height": h_px,
                    "fill_hex": "#10141C",
                    "corner_radius": 24,
                    "target_group": "BG",
                },
            )
            assert sh1.get("ok"), f"ps_add_shape_layer (rect) failed: {sh1}"

            sh2 = client.call_tool(
                "ps_add_shape_layer",
                {
                    "name": "Cutline_Ring",
                    "shape_type": "circle",
                    "x": 140,
                    "y": 140,
                    "width": w_px - 280,
                    "height": h_px - 280,
                    "stroke_only": True,
                    "stroke_hex": "#26A197",
                    "stroke_px": 6,
                    "target_group": "DECOR",
                },
            )
            assert sh2.get("ok"), f"ps_add_shape_layer (circle) failed: {sh2}"

            # Layer styles (stroke + shadow + overlay on a test badge)
            sh3 = client.call_tool(
                "ps_add_shape_layer",
                {
                    "name": "Hex_Accent",
                    "shape_type": "polygon",
                    "x": 200,
                    "y": 180,
                    "width": 220,
                    "height": 220,
                    "sides": 6,
                    "fill_hex": "#FC036E",
                    "target_group": "DECOR",
                },
            )
            assert sh3.get("ok"), f"ps_add_shape_layer (polygon) failed: {sh3}"

            sty = client.call_tool(
                "ps_apply_layer_style",
                {
                    "layer_name": "Hex_Accent",
                    "stroke_hex": "#FFFFFF",
                    "stroke_px": 4,
                    "shadow_hex": "#000000",
                    "shadow_distance": 10,
                    "shadow_size": 18,
                    "shadow_opacity": 70,
                },
            )
            assert sty.get("ok"), f"ps_apply_layer_style failed: {sty}"

            # Place image as Smart Object & replace contents
            pl = client.call_tool(
                "ps_place_image",
                {
                    "file_path": str(img1),
                    "layer_name": "ART_SMART_SLOT",
                    "x": 460,
                    "y": 180,
                    "width": 320,
                    "height": 320,
                    "fit_mode": "contain",
                    "target_group": "ART",
                },
            )
            assert pl.get("ok") and pl["data"]["kind"] == "SMART_OBJECT", f"ps_place_image failed: {pl}"

            rep = client.call_tool(
                "ps_replace_smart_object",
                {"layer_name": "ART_SMART_SLOT", "new_file_path": str(img2)},
            )
            assert rep.get("ok"), f"ps_replace_smart_object failed: {rep}"

            # UTF-8 Chinese text layer at 300 DPI
            txt = client.call_tool(
                "ps_add_text_layer",
                {
                    "name": "ZH_Title",
                    "text": "賽車初音 × RoboMaster\n2025 聯名周邊測試",
                    "x": w_px / 2,
                    "y": 600,
                    "size_px": 56,
                    "font": "NotoSansSC-Bold",
                    "color_hex": "#FFFFFF",
                    "justification": "CENTER",
                    "leading_px": 72,
                    "target_group": "TEXT",
                },
            )
            assert txt.get("ok"), f"ps_add_text_layer failed: {txt}"
            tb = txt["data"]["bounds"]
            th = tb[3] - tb[1]
            # 2 lines of 56px text should be roughly 100..220 px tall (NOT 4.17x = 500+ px!)
            assert 80 <= th <= 260, f"Unexpected 300 DPI text height ({th}px), bounds={tb}"
            print(f"  OK ps_add_text_layer (UTF-8 Chinese @ 300 DPI) -> height={th:.1f}px, font={txt['data']['font_used']}")

            # Layer management
            m1 = client.call_tool("ps_manage_layer", {"action": "set_opacity", "layer_name": "Hex_Accent", "opacity": 85})
            m2 = client.call_tool("ps_manage_layer", {"action": "set_blend_mode", "layer_name": "Hex_Accent", "blend_mode": "SCREEN"})
            assert m1.get("ok") and m2.get("ok"), f"ps_manage_layer failed: {m1} / {m2}"

            # Swatch loading if master .aco exists
            if ACO_TEST_PATH.exists():
                sw = client.call_tool("ps_load_swatches", {"aco_path": str(ACO_TEST_PATH), "replace_existing": False})
                assert sw.get("ok"), f"ps_load_swatches failed: {sw}"
                print(f"  OK ps_load_swatches -> {ACO_TEST_PATH.name}")

            # Document info & list documents
            info = client.call_tool("ps_get_document_info", {})
            assert info.get("ok") and len(info["data"]["layers"]) >= 4, f"ps_get_document_info failed: {info}"
            docs = client.call_tool("ps_list_documents", {})
            assert docs.get("ok") and docs["data"]["count"] >= 1, f"ps_list_documents failed: {docs}"

            # Export PNG + QA Check + Save & Close PSD
            exp = client.call_tool("ps_export_image", {"output_path": str(out_png), "format": "PNG", "hide_guides": True})
            assert exp.get("ok") and out_png.exists() and out_png.stat().st_size > 1000, f"ps_export_image failed: {exp}"

            qa = client.call_tool("ps_qa_check", {"safe_margin_px": safe_px, "png_path": str(out_png)})
            assert qa.get("ok") and qa["data"]["dpi_ok"], f"ps_qa_check failed: {qa}"
            assert qa.get("png_audit", {}).get("ok") and not qa["png_audit"]["looks_blank"], f"PNG audit failed: {qa}"
            print(f"  OK ps_qa_check -> pass={qa['data']['pass']}, offenders={qa['data']['offenders_count']}, png_bytes={qa['png_audit']['file_size_bytes']}")

            sv = client.call_tool("ps_save_document", {"output_path": str(out_psd), "close_after": True})
            assert sv.get("ok") and out_psd.exists() and out_psd.stat().st_size > 10000, f"ps_save_document failed: {sv}"
            print(f"  OK ps_save_document -> {out_psd.stat().st_size} bytes (closed)")

            # Escape hatch ps_run_jsx
            jsx_res = client.call_tool("ps_run_jsx", {"jsx_code": "return { ver: app.version, lib: PS_LIB_VERSION };"})
            assert jsx_res.get("ok") and jsx_res["result"]["lib"] == "1.0.0", f"ps_run_jsx failed: {jsx_res}"
            print(f"  OK ps_run_jsx -> {jsx_res['result']}")

        print(f"[4/4] ALL SMOKE TESTS PASSED in {time.time() - t_start:.2f}s!")
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
