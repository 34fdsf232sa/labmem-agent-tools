"""
Adobe Photoshop 2025 Local MCP Server (Windows COM + ExtendScript ES3)
======================================================================
Production-grade stdio FastMCP server driving local Adobe Photoshop 2025 via
pywin32 COM (`Photoshop.Application`) and an ES3 ExtendScript helper library.

Key engineering safeguards:
- Dedicated STA COM worker thread (prevents RPC_E_WRONG_THREAD across async calls)
- Detached interactive Photoshop launch fallback (avoids COM /automation shutdown hangs)
- DialogModes.NO enforced on every call (never hangs on modal prompts)
- 300 DPI text sizing via UnitValue(n * 72 / doc.resolution, "pt")
- UTF-8 Chinese/Unicode text passed via temporary UTF-8 files (never raw JSX literals)
- ActionManager descriptors for vector shapes, layer styles (FrFX/DrSh/SoFi), Smart Objects, and .aco swatches
"""

from __future__ import annotations

import json
import math
import os
import queue
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
from PIL import Image
import pythoncom
import win32com.client
from mcp.server.fastmcp import FastMCP

# ---------------------------------------------------------------------------
# Paths & Constants
# ---------------------------------------------------------------------------
SERVER_DIR = Path(__file__).resolve().parent
JSX_LIB_PATH = SERVER_DIR / "jsx_lib.jsx"
PHOTOSHOP_EXE = os.environ.get(
    "PHOTOSHOP_EXE", r"C:\Program Files\Adobe\Adobe Photoshop 2025\Photoshop.exe"
)
PHOTOSHOP_PROGID = "Photoshop.Application"
PS_DISPLAY_NO_DIALOGS = 1

# RoboMaster x GOODSMILE RACING curated starter themes
THEMES: dict[str, dict[str, str]] = {
    "rm_gsr_2025": {
        "bg": "#10141C",
        "bg_alt": "#1A2230",
        "primary": "#26A197",
        "accent": "#FC036E",
        "accent_alt": "#00A8FF",
        "red_alliance": "#FF2A3C",
        "text_main": "#FFFFFF",
        "text_muted": "#9FB4C7",
        "placeholder": "#222C3A",
        "cutline": "#FF00FF",
        "white_ink": "#FFFFFF",
        "guide_bleed": "#FF00FF",
        "guide_trim": "#00E5FF",
        "guide_safe": "#00FF66",
    },
    "rm_arena_dark": {
        "bg": "#0B0E14",
        "bg_alt": "#161B26",
        "primary": "#00A8FF",
        "accent": "#FF2A3C",
        "accent_alt": "#FFD400",
        "red_alliance": "#FF2A3C",
        "text_main": "#FFFFFF",
        "text_muted": "#9CA3AF",
        "placeholder": "#1F2937",
        "cutline": "#FF00FF",
        "white_ink": "#FFFFFF",
        "guide_bleed": "#FF00FF",
        "guide_trim": "#00E5FF",
        "guide_safe": "#00FF66",
    },
    "gsr_tactical_2022": {
        "bg": "#0E1216",
        "bg_alt": "#1B242B",
        "primary": "#A1E007",
        "accent": "#1EC5D3",
        "accent_alt": "#CCE841",
        "red_alliance": "#FF2A3C",
        "text_main": "#FFFFFF",
        "text_muted": "#A3B8B4",
        "placeholder": "#1E2B2A",
        "cutline": "#FF00FF",
        "white_ink": "#FFFFFF",
        "guide_bleed": "#FF00FF",
        "guide_trim": "#00E5FF",
        "guide_safe": "#00FF66",
    },
}

# Print-ready 300 DPI merch presets (all dimensions in mm)
MERCH_PRESETS: dict[str, dict[str, Any]] = {
    "badge_58mm": {
        "label": "58mm Tin Badge (58mm 吧唧/胸章)",
        "trim_w_mm": 58.0,
        "trim_h_mm": 58.0,
        "bleed_mm": 6.0,       # 70x70mm total wrap canvas
        "safe_mm": 3.0,        # 52mm safe circle inside 58mm trim
        "dpi": 300.0,
        "color_mode": "RGB",
        "circular": True,
        "transparent_bg": False,
        "has_cutline": False,
        "has_white_ink": False,
        "default_title": "RM x GSR 2025",
        "default_subtitle": "58MM BADGE TEMPLATE",
    },
    "badge_75mm": {
        "label": "75mm Tin Badge (75mm 大吧唧/胸章)",
        "trim_w_mm": 75.0,
        "trim_h_mm": 75.0,
        "bleed_mm": 6.0,       # 87x87mm total wrap canvas
        "safe_mm": 3.5,        # 68mm safe circle
        "dpi": 300.0,
        "color_mode": "RGB",
        "circular": True,
        "transparent_bg": False,
        "has_cutline": False,
        "has_white_ink": False,
        "default_title": "RM x GSR 2025",
        "default_subtitle": "75MM BADGE TEMPLATE",
    },
    "standee_150mm": {
        "label": "150mm Acrylic Standee (150mm 壓克力立牌)",
        "trim_w_mm": 100.0,
        "trim_h_mm": 150.0,
        "bleed_mm": 5.0,       # 110x160mm canvas with die-cut margin
        "safe_mm": 5.0,
        "dpi": 300.0,
        "color_mode": "RGB",
        "circular": False,
        "transparent_bg": True,
        "has_cutline": True,
        "has_white_ink": True,
        "standee_tab": True,
        "default_title": "RACING UNIT 01",
        "default_subtitle": "150MM ACRYLIC STANDEE",
    },
    "keychain_60mm": {
        "label": "60mm Acrylic Keychain (60mm 壓克力掛件/鑰匙圈)",
        "trim_w_mm": 60.0,
        "trim_h_mm": 60.0,
        "bleed_mm": 5.0,       # 70x70mm canvas
        "safe_mm": 4.0,
        "dpi": 300.0,
        "color_mode": "RGB",
        "circular": False,
        "transparent_bg": True,
        "has_cutline": True,
        "has_white_ink": True,
        "keychain_hole": True,
        "default_title": "RM x GSR",
        "default_subtitle": "60MM KEYCHAIN",
    },
    "mousepad_900x400": {
        "label": "900x400mm Desk Mat / Mousepad (900x400mm 鎖邊桌墊)",
        "trim_w_mm": 900.0,
        "trim_h_mm": 400.0,
        "bleed_mm": 5.0,       # 910x410mm = 10748x4843 px @ 300 DPI
        "safe_mm": 15.0,       # 15mm stitched-edge safe zone
        "dpi": 300.0,
        "color_mode": "RGB",
        "circular": False,
        "transparent_bg": False,
        "has_cutline": False,
        "has_white_ink": False,
        "default_title": "ROBOMASTER x GOODSMILE RACING",
        "default_subtitle": "DESK MAT 900x400MM // 300 DPI MASTER TEMPLATE",
    },
    "poster_a3": {
        "label": "A3 Print Poster (297x420mm A3 宣傳海報)",
        "trim_w_mm": 297.0,
        "trim_h_mm": 420.0,
        "bleed_mm": 3.0,       # 303x426mm
        "safe_mm": 15.0,
        "dpi": 300.0,
        "color_mode": "RGB",
        "circular": False,
        "transparent_bg": False,
        "has_cutline": False,
        "has_white_ink": False,
        "default_title": "ROBOMASTER x GSR",
        "default_subtitle": "A3 EVENT POSTER // 300 DPI",
    },
    "poster_a4": {
        "label": "A4 Print Poster (210x297mm A4 海報/傳單)",
        "trim_w_mm": 210.0,
        "trim_h_mm": 297.0,
        "bleed_mm": 3.0,       # 216x303mm
        "safe_mm": 12.0,
        "dpi": 300.0,
        "color_mode": "RGB",
        "circular": False,
        "transparent_bg": False,
        "has_cutline": False,
        "has_white_ink": False,
        "default_title": "ROBOMASTER x GSR",
        "default_subtitle": "A4 PRINT TEMPLATE // 300 DPI",
    },
    "tee_a3": {
        "label": "A3 DTF Tee Print Area (297x420mm 戰隊服 DTF 印花區)",
        "trim_w_mm": 297.0,
        "trim_h_mm": 420.0,
        "bleed_mm": 0.0,       # DTF exact print zone on transparent BG
        "safe_mm": 12.0,
        "dpi": 300.0,
        "color_mode": "RGB",
        "circular": False,
        "transparent_bg": True,
        "has_cutline": False,
        "has_white_ink": True,
        "default_title": "TEAM APPAREL",
        "default_subtitle": "A3 DTF PRINT // TRANSPARENT",
    },
    "sticker_sheet_a5": {
        "label": "A5 Kiss-Cut Sticker Sheet (148x210mm A5 模切貼紙組)",
        "trim_w_mm": 148.0,
        "trim_h_mm": 210.0,
        "bleed_mm": 3.0,       # 154x216mm
        "safe_mm": 8.0,
        "dpi": 300.0,
        "color_mode": "RGB",
        "circular": False,
        "transparent_bg": False,
        "has_cutline": True,
        "has_white_ink": True,
        "sticker_grid": True,
        "default_title": "RM x GSR DECAL PACK",
        "default_subtitle": "A5 KISS-CUT STICKER SHEET",
    },
    "pit_pass_90x130": {
        "label": "90x130mm Pit Pass / Lanyard Credential (90x130mm 賽場工作證)",
        "trim_w_mm": 90.0,
        "trim_h_mm": 130.0,
        "bleed_mm": 3.0,       # 96x136mm = 1134x1606 px @ 300 DPI
        "safe_mm": 6.0,
        "dpi": 300.0,
        "color_mode": "RGB",
        "circular": False,
        "transparent_bg": False,
        "has_cutline": True,
        "has_white_ink": False,
        "lanyard_slot": True,
        "default_title": "PIT ACCESS PASS",
        "default_subtitle": "ROBOMASTER x GSR // CREW CREDENTIAL",
    },
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _js_escape(s: str) -> str:
    """Encode any Python string as an ASCII-only ES3 string literal."""
    out = ['"']
    for ch in s:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 0x20 or code > 0x7E:
            if code <= 0xFFFF:
                out.append(f"\\u{code:04x}")
            else:
                # UTF-16 surrogate pair for supplementary plane
                cp = code - 0x10000
                hi = 0xD800 + (cp >> 10)
                lo = 0xDC00 + (cp & 0x3FF)
                out.append(f"\\u{hi:04x}\\u{lo:04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _js_val(v: Any) -> str:
    """Serialize Python primitive/list/dict to ES3 literal (ASCII-only)."""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        if math.isnan(v) or math.isinf(v):
            return "null"
        return repr(v)
    if isinstance(v, str):
        return _js_escape(v)
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(_js_val(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ",".join(f"{_js_escape(str(k))}:{_js_val(val)}" for k, val in v.items()) + "}"
    return _js_escape(str(v))


def _mm_to_px(mm: float, dpi: float) -> int:
    return int(round((mm / 25.4) * dpi))


def _is_photoshop_running() -> bool:
    try:
        res = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Photoshop.exe", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return "Photoshop.exe" in (res.stdout or "")
    except Exception:
        return False


def _launch_photoshop_detached() -> bool:
    if not Path(PHOTOSHOP_EXE).exists():
        return False
    creation_flags = (
        subprocess.DETACHED_PROCESS
        | subprocess.CREATE_NEW_PROCESS_GROUP
        | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    )
    try:
        subprocess.Popen(
            [PHOTOSHOP_EXE],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation_flags,
            close_fds=True,
        )
        return True
    except Exception:
        # Fallback without CREATE_BREAKAWAY_FROM_JOB if job denies breakaway
        try:
            subprocess.Popen(
                [PHOTOSHOP_EXE],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                close_fds=True,
            )
            return True
        except Exception:
            return False


# ---------------------------------------------------------------------------
# Dedicated STA COM Worker Thread
# ---------------------------------------------------------------------------
class PhotoshopCOMBridge:
    """Thread-safe STA COM bridge to local Adobe Photoshop 2025."""

    def __init__(self) -> None:
        self._q: queue.Queue[tuple[Callable[[], Any], queue.Queue[tuple[bool, Any]]]] = queue.Queue()
        self._app: Any = None
        self._thread = threading.Thread(target=self._worker_loop, name="ps-com-sta", daemon=True)
        self._thread.start()

    def _worker_loop(self) -> None:
        pythoncom.CoInitialize()
        try:
            while True:
                fn, resp_q = self._q.get()
                try:
                    result = fn()
                    resp_q.put((True, result))
                except Exception as exc:
                    resp_q.put((False, exc))
        finally:
            pythoncom.CoUninitialize()

    def _submit(self, fn: Callable[[], Any], timeout: float = 180.0) -> Any:
        resp_q: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)
        self._q.put((fn, resp_q))
        ok, payload = resp_q.get(timeout=timeout)
        if not ok:
            raise payload
        return payload

    def _connect_sta(self, launch_if_needed: bool = True) -> Any:
        if self._app is not None:
            try:
                _ = self._app.Version
                return self._app
            except Exception:
                self._app = None

        running = _is_photoshop_running()
        if not running:
            if not launch_if_needed:
                return None
            launched = _launch_photoshop_detached()
            if launched:
                deadline = time.time() + 45.0
                last_err: Optional[Exception] = None
                while time.time() < deadline:
                    time.sleep(1.2)
                    try:
                        app = win32com.client.GetActiveObject(PHOTOSHOP_PROGID)
                        _ = app.Version
                        self._app = app
                        return self._app
                    except Exception as e:
                        last_err = e
                # Fallback to Dispatch if GetActiveObject did not bind yet
                try:
                    app = win32com.client.Dispatch(PHOTOSHOP_PROGID)
                    _ = app.Version
                    self._app = app
                    return self._app
                except Exception as e:
                    raise RuntimeError(
                        f"Photoshop launched but COM did not become ready within 45s: {e} (last: {last_err})"
                    ) from e

        # Photoshop is already running (or executable path not found, let COM resolve)
        last_err = None
        for attempt in range(4):
            try:
                try:
                    app = win32com.client.GetActiveObject(PHOTOSHOP_PROGID)
                except Exception:
                    app = win32com.client.Dispatch(PHOTOSHOP_PROGID)
                _ = app.Version
                self._app = app
                return self._app
            except Exception as e:
                last_err = e
                self._app = None
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"Failed to connect to Photoshop COM ({PHOTOSHOP_PROGID}): {last_err}")

    def status(self, launch_if_needed: bool = False) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            running = _is_photoshop_running()
            exe_exists = Path(PHOTOSHOP_EXE).exists()
            if not running and not launch_if_needed:
                return {
                    "ok": True,
                    "running": False,
                    "exe_path": PHOTOSHOP_EXE,
                    "exe_exists": exe_exists,
                    "version": None,
                    "active_document": None,
                    "open_documents": [],
                    "open_documents_count": 0,
                }
            app = self._connect_sta(launch_if_needed=launch_if_needed)
            if app is None:
                return {
                    "ok": True,
                    "running": False,
                    "exe_path": PHOTOSHOP_EXE,
                    "exe_exists": exe_exists,
                    "version": None,
                    "active_document": None,
                    "open_documents": [],
                    "open_documents_count": 0,
                }
            res = self._exec_jsx_sta(
                """
                var docs = [];
                for (var i = 0; i < app.documents.length; i++) {
                    docs.push(app.documents[i].name);
                }
                var activeName = app.documents.length > 0 ? app.activeDocument.name : null;
                return {
                    version: app.version,
                    build: String(app.build || ""),
                    active_document: activeName,
                    open_documents: docs,
                    open_documents_count: docs.length,
                    fonts_count: app.fonts.length
                };
                """,
                include_lib=True,
                launch_if_needed=launch_if_needed,
            )
            data = res.get("data", {})
            return {
                "ok": True,
                "running": True,
                "exe_path": PHOTOSHOP_EXE,
                "exe_exists": exe_exists,
                **data,
            }

        return self._submit(_op)

    def _exec_jsx_sta(
        self,
        body_js: str,
        include_lib: bool = True,
        launch_if_needed: bool = True,
        raw_mode: bool = False,
    ) -> dict[str, Any]:
        app = self._connect_sta(launch_if_needed=launch_if_needed)
        if app is None:
            raise RuntimeError("Adobe Photoshop is not running. Call ps_status(launch_if_needed=True) first.")

        lib_path_js = _js_escape(str(JSX_LIB_PATH).replace("\\", "/"))
        if raw_mode:
            if include_lib:
                script = (
                    f"$.evalFile(new File({lib_path_js}));\n"
                    "psInitUnits();\n"
                    "var __ps_res;\n"
                    "try {\n"
                    "  var __raw = (function(){\n"
                    f"{body_js}\n"
                    "  })();\n"
                    '  __ps_res = psToJson({ok: true, result: __raw === undefined ? null : __raw});\n'
                    "} catch (e) {\n"
                    '  __ps_res = psToJson({ok: false, error: String(e.message || e), line: e.line || null});\n'
                    "}\n"
                    "__ps_res;\n"
                )
            else:
                script = (
                    "app.displayDialogs = DialogModes.NO;\n"
                    "var __ps_res;\n"
                    "try {\n"
                    f"  var __raw = (function(){{\n{body_js}\n  }})();\n"
                    '  __ps_res = String(__raw === undefined ? "" : __raw);\n'
                    "} catch (e) {\n"
                    '  __ps_res = "ERR line " + (e.line || "?") + ": " + String(e.message || e);\n'
                    "}\n"
                    "__ps_res;\n"
                )
        else:
            script = (
                f"$.evalFile(new File({lib_path_js}));\n"
                "psInitUnits();\n"
                "var __ps_res;\n"
                "try {\n"
                "  var __data = (function(){\n"
                f"{body_js}\n"
                "  })();\n"
                '  __ps_res = psToJson({ok: true, data: __data === undefined ? null : __data});\n'
                "} catch (e) {\n"
                '  __ps_res = psToJson({ok: false, error: String(e.message || e), line: e.line || null});\n'
                "}\n"
                "__ps_res;\n"
            )

        tmp_file = Path(tempfile.gettempdir()) / f"psmcp_{uuid.uuid4().hex}.jsx"
        tmp_file.write_text(script, encoding="ascii", errors="strict")
        try:
            last_err: Optional[Exception] = None
            for attempt in range(3):
                try:
                    raw_out = app.DoJavaScriptFile(str(tmp_file), [], PS_DISPLAY_NO_DIALOGS)
                    break
                except Exception as exc:
                    last_err = exc
                    # Retry transient COM busy / disconnected errors
                    self._app = None
                    if attempt < 2:
                        time.sleep(1.0 * (attempt + 1))
                        app = self._connect_sta(launch_if_needed=True)
                    else:
                        raise RuntimeError(f"Photoshop DoJavaScriptFile failed: {exc}") from exc
            else:
                raise RuntimeError(f"Photoshop DoJavaScriptFile failed: {last_err}")
        finally:
            try:
                tmp_file.unlink(missing_ok=True)
            except Exception:
                pass

        if raw_mode and not include_lib:
            return {"ok": not str(raw_out).startswith("ERR "), "raw_output": str(raw_out or "")}

        if not raw_out:
            return {"ok": False, "error": "Photoshop returned empty result."}
        try:
            parsed = json.loads(str(raw_out))
        except json.JSONDecodeError:
            return {"ok": True, "raw_output": str(raw_out)}
        return parsed

    def run_jsx_structured(self, body_js: str, timeout: float = 180.0) -> dict[str, Any]:
        return self._submit(lambda: self._exec_jsx_sta(body_js, include_lib=True, launch_if_needed=True), timeout=timeout)

    def run_jsx_raw(self, jsx_code: str, include_lib: bool = True, timeout: float = 180.0) -> dict[str, Any]:
        return self._submit(
            lambda: self._exec_jsx_sta(jsx_code, include_lib=include_lib, launch_if_needed=True, raw_mode=True),
            timeout=timeout,
        )


bridge = PhotoshopCOMBridge()
mcp = FastMCP("photoshop-2025")


def _fmt(res: dict[str, Any]) -> str:
    return json.dumps(res, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# MCP Tools
# ---------------------------------------------------------------------------
@mcp.tool()
def ps_status(launch_if_needed: bool = False) -> str:
    """Check Adobe Photoshop 2025 status, optionally launching it if not running.

    Returns running state, version, executable path, active document, and list of open documents.
    """
    return _fmt(bridge.status(launch_if_needed=launch_if_needed))


@mcp.tool()
def ps_list_fonts(query: str = "", limit: int = 100) -> str:
    """Search or list installed Photoshop PostScript font names.

    Args:
        query: Optional case-insensitive substring filter matching postScriptName or display name.
        limit: Maximum number of fonts to return (default 100, max 500).
    """
    lim = max(1, min(500, int(limit)))
    body = f"""
    var q = {_js_val(query.lower())};
    var lim = {lim};
    var total = app.fonts.length;
    var matches = [];
    for (var i = 0; i < total; i++) {{
        var f = app.fonts[i];
        var psn = String(f.postScriptName || "");
        var nm = String(f.name || "");
        if (!q || psn.toLowerCase().indexOf(q) >= 0 || nm.toLowerCase().indexOf(q) >= 0) {{
            matches.push({{
                postScriptName: psn,
                name: nm,
                family: String(f.family || ""),
                style: String(f.style || "")
            }});
            if (matches.length >= lim) break;
        }}
    }}
    return {{ total_installed: total, returned: matches.length, query: {_js_val(query)}, fonts: matches }};
    """
    return _fmt(bridge.run_jsx_structured(body))


@mcp.tool()
def ps_list_documents() -> str:
    """List all currently open documents in Adobe Photoshop 2025 with dimensions, DPI, and color mode."""
    body = """
    var activeName = app.documents.length > 0 ? app.activeDocument.name : null;
    var out = [];
    for (var i = 0; i < app.documents.length; i++) {
        var d = app.documents[i];
        var w = d.width.as("px");
        var h = d.height.as("px");
        var dpi = d.resolution;
        var fpath = null;
        try { fpath = d.fullName.fsName; } catch (e) {}
        out.push({
            index: i,
            name: d.name,
            path: fpath,
            is_active: (d.name === activeName),
            width_px: w,
            height_px: h,
            width_mm: psPxToMm(w, dpi),
            height_mm: psPxToMm(h, dpi),
            dpi: dpi,
            color_mode: psDocModeStr(d),
            top_level_layers: d.layers.length
        });
    }
    return { count: out.length, active_document: activeName, documents: out };
    """
    return _fmt(bridge.run_jsx_structured(body))


@mcp.tool()
def ps_get_document_info(doc_name: str = "") -> str:
    """Get full metadata and recursive layer tree for the active or named Photoshop document.

    Args:
        doc_name: Optional open document name. Uses active document when empty.
    """
    body = f"""
    var d = psGetDoc({_js_val(doc_name)});
    var w = d.width.as("px");
    var h = d.height.as("px");
    var dpi = d.resolution;
    var fpath = null;
    try {{ fpath = d.fullName.fsName; }} catch (e) {{}}
    var guides = [];
    for (var i = 0; i < d.guides.length; i++) {{
        var g = d.guides[i];
        guides.push({{
            direction: g.direction === Direction.HORIZONTAL ? "H" : "V",
            position_px: Math.round(g.coordinate.as("px") * 10) / 10
        }});
    }}
    return {{
        name: d.name,
        path: fpath,
        width_px: w,
        height_px: h,
        width_mm: psPxToMm(w, dpi),
        height_mm: psPxToMm(h, dpi),
        dpi: dpi,
        color_mode: psDocModeStr(d),
        guides_count: guides.length,
        guides: guides,
        layers: psWalkLayers(d, "")
    }};
    """
    return _fmt(bridge.run_jsx_structured(body))


@mcp.tool()
def ps_create_document(
    name: str = "Untitled",
    width_px: int = 0,
    height_px: int = 0,
    width_mm: float = 0.0,
    height_mm: float = 0.0,
    dpi: float = 300.0,
    color_mode: str = "RGB",
    background: str = "TRANSPARENT",
    bleed_mm: float = 0.0,
    safe_margin_mm: float = 0.0,
    create_guides_group: bool = True,
) -> str:
    """Create a new Photoshop document using pixel or millimeter dimensions.

    If width_mm/height_mm are given alongside bleed_mm, the canvas automatically includes
    bleed_mm on all four sides (width_mm + 2*bleed_mm) and adds trim & safe guides plus a
    hidden `_GUIDES` vector overlay group.

    Args:
        name: Document name.
        width_px: Canvas width in pixels (used if width_mm <= 0).
        height_px: Canvas height in pixels (used if height_mm <= 0).
        width_mm: Trim width in millimeters (converted at `dpi`).
        height_mm: Trim height in millimeters (converted at `dpi`).
        dpi: Resolution in pixels per inch (default 300.0).
        color_mode: "RGB", "CMYK", or "GRAYSCALE".
        background: "TRANSPARENT", "WHITE", or "BACKGROUND".
        bleed_mm: Bleed margin per side in mm (added to width_mm/height_mm).
        safe_margin_mm: Safe margin inward from trim edge in mm.
        create_guides_group: Create hidden `_GUIDES` group showing bleed/trim/safe boxes.
    """
    if width_mm > 0 and height_mm > 0:
        total_w_mm = width_mm + 2.0 * bleed_mm
        total_h_mm = height_mm + 2.0 * bleed_mm
        w_px = _mm_to_px(total_w_mm, dpi)
        h_px = _mm_to_px(total_h_mm, dpi)
    elif width_px > 0 and height_px > 0:
        w_px = int(width_px)
        h_px = int(height_px)
    else:
        return _fmt({"ok": False, "error": "Provide either (width_px, height_px) or (width_mm, height_mm)."})

    bleed_px = _mm_to_px(bleed_mm, dpi) if bleed_mm > 0 else 0
    safe_px = _mm_to_px(bleed_mm + safe_margin_mm, dpi) if safe_margin_mm > 0 else 0

    mode_key = color_mode.upper().strip()
    mode_js_map = {
        "RGB": "NewDocumentMode.RGB",
        "CMYK": "NewDocumentMode.CMYK",
        "GRAYSCALE": "NewDocumentMode.GRAYSCALE",
    }
    if mode_key not in mode_js_map:
        return _fmt({"ok": False, "error": f"Unsupported color_mode: {color_mode}. Use RGB, CMYK, or GRAYSCALE."})

    bg_key = background.upper().strip()
    bg_js_map = {
        "TRANSPARENT": "DocumentFill.TRANSPARENT",
        "WHITE": "DocumentFill.WHITE",
        "BACKGROUND": "DocumentFill.BACKGROUNDCOLOR",
    }
    bg_js = bg_js_map.get(bg_key, "DocumentFill.TRANSPARENT")

    body = f"""
    var d = app.documents.add(
        new UnitValue({w_px}, "px"),
        new UnitValue({h_px}, "px"),
        {float(dpi)},
        {_js_val(name)},
        {mode_js_map[mode_key]},
        {bg_js},
        1.0
    );
    var bleedPx = {bleed_px};
    var safePx = {safe_px};
    if (bleedPx > 0) psAddMarginGuides(d, bleedPx);
    if (safePx > 0) psAddMarginGuides(d, safePx);

    if ({_js_val(bool(create_guides_group))} && (bleedPx > 0 || safePx > 0)) {{
        var g = psEnsureGroup(d, "_GUIDES");
        var strokePx = Math.max(2, Math.round(Math.min({w_px}, {h_px}) * 0.002));
        if (bleedPx > 0) {{
            psCreateShapeLayer(
                d, "GUIDE_BLEED_OUTER",
                [psPolySubPath(psRectPts(0, 0, {w_px}, {h_px}), true)],
                "#FF00FF", {{ hex: "#FF00FF", px: strokePx, position: "inside", opacity: 85 }}, 0, g
            );
            psCreateShapeLayer(
                d, "GUIDE_TRIM_EDGE",
                [psPolySubPath(psRectPts(bleedPx, bleedPx, {w_px} - bleedPx, {h_px} - bleedPx), true)],
                "#00E5FF", {{ hex: "#00E5FF", px: strokePx, position: "center", opacity: 90 }}, 0, g
            );
        }}
        if (safePx > 0) {{
            psCreateShapeLayer(
                d, "GUIDE_SAFE_AREA",
                [psPolySubPath(psRectPts(safePx, safePx, {w_px} - safePx, {h_px} - safePx), true)],
                "#00FF66", {{ hex: "#00FF66", px: strokePx, position: "center", opacity: 90 }}, 0, g
            );
        }}
        g.visible = false;
    }}
    return {{
        name: d.name,
        width_px: d.width.as("px"),
        height_px: d.height.as("px"),
        width_mm: psPxToMm(d.width.as("px"), d.resolution),
        height_mm: psPxToMm(d.height.as("px"), d.resolution),
        dpi: d.resolution,
        color_mode: psDocModeStr(d),
        bleed_px: bleedPx,
        safe_inset_px: safePx
    }};
    """
    return _fmt(bridge.run_jsx_structured(body))


@mcp.tool()
def ps_open_document(file_path: str) -> str:
    """Open a local PSD, PSB, PNG, JPG, TIFF, or PDF file in Adobe Photoshop 2025."""
    p = str(Path(file_path).resolve())
    if not Path(p).exists():
        return _fmt({"ok": False, "error": f"File not found: {p}"})
    body = f"""
    var f = new File({_js_val(p.replace(chr(92), "/"))});
    var d = app.open(f);
    return {{
        name: d.name,
        path: f.fsName,
        width_px: d.width.as("px"),
        height_px: d.height.as("px"),
        dpi: d.resolution,
        color_mode: psDocModeStr(d)
    }};
    """
    return _fmt(bridge.run_jsx_structured(body))


@mcp.tool()
def ps_save_document(output_path: str = "", doc_name: str = "", close_after: bool = False) -> str:
    """Save the active or named Photoshop document as PSD (or in-place if output_path is empty).

    Args:
        output_path: Target .psd path. If omitted, saves the already-backed document in place.
        doc_name: Optional open document name.
        close_after: Close document after saving when True.
    """
    norm = str(Path(output_path).resolve()).replace("\\", "/") if output_path else ""
    body = f"""
    var d = psGetDoc({_js_val(doc_name)});
    var outPath = {_js_val(norm)};
    var saved = "";
    if (outPath) {{
        saved = psSavePsd(d, outPath);
    }} else {{
        d.save();
        try {{ saved = d.fullName.fsName; }} catch (e) {{ saved = d.name; }}
    }}
    var docTitle = d.name;
    if ({_js_val(bool(close_after))}) {{
        d.close(SaveOptions.DONOTSAVECHANGES);
    }}
    return {{ document: docTitle, saved_path: saved, closed: {_js_val(bool(close_after))} }};
    """
    return _fmt(bridge.run_jsx_structured(body))


@mcp.tool()
def ps_export_image(
    output_path: str,
    format: str = "PNG",
    quality: int = 10,
    hide_guides: bool = True,
    doc_name: str = "",
) -> str:
    """Export the active or named Photoshop document as PNG, JPG, TIFF, or PDF.

    Automatically hides `_GUIDES` during export when `hide_guides=True` and safely handles
    CMYK-to-RGB conversion when exporting PNG.
    """
    norm = str(Path(output_path).resolve()).replace("\\", "/")
    body = f"""
    var d = psGetDoc({_js_val(doc_name)});
    var outPath = psExportImage(d, {_js_val(norm)}, {_js_val(format)}, {int(quality)}, {_js_val(bool(hide_guides))});
    return {{
        document: d.name,
        format: {_js_val(format.upper())},
        exported_path: outPath,
        width_px: d.width.as("px"),
        height_px: d.height.as("px"),
        dpi: d.resolution
    }};
    """
    return _fmt(bridge.run_jsx_structured(body))


@mcp.tool()
def ps_manage_layer(
    action: str,
    layer_name: str,
    new_name: str = "",
    parent_group: str = "",
    visible: bool = True,
    opacity: float = 100.0,
    fill_opacity: float = -1.0,
    blend_mode: str = "NORMAL",
    x: float = 0.0,
    y: float = 0.0,
    scale_x: float = 100.0,
    scale_y: float = 100.0,
    clip: bool = True,
    relative_layer: str = "",
    placement: str = "BEFORE",
    doc_name: str = "",
) -> str:
    """Manage layers and groups in Photoshop.

    Supported `action` values:
    - `create_group`: Create group `layer_name` (optionally inside `parent_group`).
    - `rename`: Rename `layer_name` to `new_name`.
    - `delete`: Delete `layer_name`.
    - `set_visibility`: Set `layer_name` visibility to `visible`.
    - `set_opacity`: Set `layer_name` `opacity` (0..100) and optionally `fill_opacity` (0..100 if >= 0).
    - `set_blend_mode`: Set `blend_mode` (NORMAL, MULTIPLY, SCREEN, OVERLAY, SOFTLIGHT, PASSTHROUGH, etc.).
    - `move_to`: Move `layer_name` so its top-left bound sits at `(x, y)` in px.
    - `scale`: Resize `layer_name` by `(scale_x, scale_y)` percent around its center.
    - `clip_to_below`: Set clipping mask (`grouped = clip`) on `layer_name`.
    - `reorder`: Move `layer_name` relative to `relative_layer` with `placement` (`BEFORE`, `AFTER`, `INSIDE`, `TOP`, `BOTTOM`).
    """
    act = action.lower().strip()
    body = f"""
    var d = psGetDoc({_js_val(doc_name)});
    var act = {_js_val(act)};
    var targetName = {_js_val(layer_name)};
    if (act === "create_group") {{
        var path = {_js_val(parent_group)} ? ({_js_val(parent_group)} + "/" + targetName) : targetName;
        var g = psEnsureGroup(d, path);
        return {{ action: act, group_name: g.name, path: path }};
    }}
    var l = psFindLayer(d, targetName);
    if (!l) throw new Error("Layer not found: " + targetName);

    if (act === "rename") {{
        var oldN = l.name;
        l.name = {_js_val(new_name)};
        return {{ action: act, old_name: oldN, new_name: l.name }};
    }} else if (act === "delete") {{
        var delName = l.name;
        l.remove();
        return {{ action: act, deleted: delName }};
    }} else if (act === "set_visibility") {{
        l.visible = {_js_val(bool(visible))};
        return {{ action: act, layer: l.name, visible: l.visible }};
    }} else if (act === "set_opacity") {{
        l.opacity = Math.max(0, Math.min(100, {float(opacity)}));
        if ({float(fill_opacity)} >= 0 && l.typename === "ArtLayer") {{
            l.fillOpacity = Math.max(0, Math.min(100, {float(fill_opacity)}));
        }}
        return {{ action: act, layer: l.name, opacity: l.opacity }};
    }} else if (act === "set_blend_mode") {{
        l.blendMode = psParseBlendMode({_js_val(blend_mode)});
        return {{ action: act, layer: l.name, blend_mode: psBlendModeStr(l) }};
    }} else if (act === "move_to") {{
        var b = psLayerBoundsPx(l);
        var dx = {float(x)} - b[0];
        var dy = {float(y)} - b[1];
        l.translate(new UnitValue(dx, "px"), new UnitValue(dy, "px"));
        return {{ action: act, layer: l.name, bounds: psLayerBoundsPx(l) }};
    }} else if (act === "scale") {{
        l.resize({float(scale_x)}, {float(scale_y)}, AnchorPosition.MIDDLECENTER);
        return {{ action: act, layer: l.name, bounds: psLayerBoundsPx(l) }};
    }} else if (act === "clip_to_below") {{
        if (l.typename !== "ArtLayer") throw new Error("Only ArtLayer supports clipping masks.");
        l.grouped = {_js_val(bool(clip))};
        return {{ action: act, layer: l.name, grouped: l.grouped }};
    }} else if (act === "reorder") {{
        var pl = {_js_val(placement.upper().strip())};
        if (pl === "TOP") {{
            l.move(d, ElementPlacement.PLACEATBEGINNING);
        }} else if (pl === "BOTTOM") {{
            l.move(d, ElementPlacement.PLACEATEND);
        }} else {{
            var rel = psFindLayer(d, {_js_val(relative_layer)});
            if (!rel) throw new Error("relative_layer not found: " + {_js_val(relative_layer)});
            var ep = ElementPlacement.PLACEBEFORE;
            if (pl === "AFTER") ep = ElementPlacement.PLACEAFTER;
            else if (pl === "INSIDE") ep = ElementPlacement.INSIDE;
            l.move(rel, ep);
        }}
        return {{ action: act, layer: l.name, placement: pl }};
    }} else {{
        throw new Error("Unsupported ps_manage_layer action: " + act);
    }}
    """
    return _fmt(bridge.run_jsx_structured(body))


@mcp.tool()
def ps_place_image(
    file_path: str,
    layer_name: str = "",
    x: float = 0.0,
    y: float = 0.0,
    width: float = 0.0,
    height: float = 0.0,
    fit_mode: str = "contain",
    target_group: str = "",
    clip_to_below: bool = False,
    doc_name: str = "",
) -> str:
    """Place a local image file as a Smart Object and optionally fit/position it inside a target box.

    Args:
        file_path: Local image path (PNG, JPG, PSD, SVG, TIFF, etc.).
        layer_name: Optional name for the placed Smart Object layer.
        x, y, width, height: Target box in px. If width & height > 0, fits image into box.
        fit_mode: "contain", "cover", "stretch", or "none".
        target_group: Optional target group path (created if absent).
        clip_to_below: Clip the placed Smart Object to the layer directly below it.
        doc_name: Optional open document name.
    """
    p = str(Path(file_path).resolve())
    if not Path(p).exists():
        return _fmt({"ok": False, "error": f"File not found: {p}"})
    body = f"""
    var d = psGetDoc({_js_val(doc_name)});
    var grp = {_js_val(target_group)} ? psEnsureGroup(d, {_js_val(target_group)}) : null;
    var l = psPlaceImageSO(
        d, {_js_val(p.replace(chr(92), "/"))}, {_js_val(layer_name)},
        {float(x)}, {float(y)}, {float(width)}, {float(height)},
        {_js_val(fit_mode)}, grp
    );
    if ({_js_val(bool(clip_to_below))}) {{
        try {{ l.grouped = true; }} catch (e) {{}}
    }}
    return {{
        layer: l.name,
        kind: psLayerKindStr(l),
        bounds: psLayerBoundsPx(l),
        grouped: !!l.grouped
    }};
    """
    return _fmt(bridge.run_jsx_structured(body))


@mcp.tool()
def ps_replace_smart_object(layer_name: str, new_file_path: str, doc_name: str = "") -> str:
    """Replace the embedded contents of an existing Smart Object layer (`placedLayerReplaceContents`)."""
    p = str(Path(new_file_path).resolve())
    if not Path(p).exists():
        return _fmt({"ok": False, "error": f"Replacement file not found: {p}"})
    body = f"""
    var d = psGetDoc({_js_val(doc_name)});
    var l = psFindLayer(d, {_js_val(layer_name)});
    if (!l) throw new Error("Layer not found: " + {_js_val(layer_name)});
    var updated = psReplaceSmartObject(d, l, {_js_val(p.replace(chr(92), "/"))});
    return {{
        layer: updated.name,
        kind: psLayerKindStr(updated),
        bounds: psLayerBoundsPx(updated),
        replaced_with: {_js_val(p)}
    }};
    """
    return _fmt(bridge.run_jsx_structured(body))


@mcp.tool()
def ps_add_text_layer(
    name: str,
    text: str,
    x: float,
    y: float,
    size_px: float = 48.0,
    font: str = "NotoSansSC-Bold",
    color_hex: str = "#FFFFFF",
    justification: str = "LEFT",
    leading_px: float = 0.0,
    tracking: int = 0,
    space_after_px: float = 0.0,
    box_width: float = 0.0,
    box_height: float = 0.0,
    target_group: str = "",
    doc_name: str = "",
) -> str:
    """Create a live editable Photoshop text layer with UTF-8 Chinese safety and exact 300 DPI sizing.

    Text content is transferred via a temporary UTF-8 file (never inline JSX literals), and pixel
    font sizes are converted through `UnitValue(n * 72 / doc.resolution, "pt")`.

    Args:
        name: Layer name.
        text: Text content (supports Traditional/Simplified Chinese, Japanese, emoji, multiline `\\n`).
        x, y: Position in px (top-left of em-box for point text; top-left of paragraph box if box_width > 0).
        size_px: Visual font height in canvas pixels (works identically at 72 or 300 DPI).
        font: Exact PostScript font name (e.g. `NotoSansSC-Black`, `NotoSansSC-Bold`, `Bahnschrift-Bold`).
        color_hex: Hex RGB color (e.g. `#FFFFFF`).
        justification: `LEFT`, `CENTER`, `RIGHT`, `LEFTJUSTIFIED`, `CENTERJUSTIFIED`, `RIGHTJUSTIFIED`, `FULLYJUSTIFIED`.
        leading_px: Optional line height in px (0 = auto leading).
        tracking: Optional character tracking (e.g. 50, 100).
        space_after_px: Optional paragraph space-after in px.
        box_width, box_height: If box_width > 0, creates a wrapping paragraph text box.
        target_group: Optional group path (created if absent).
        doc_name: Optional open document name.
    """
    tmp_txt = Path(tempfile.gettempdir()) / f"psmcp_txt_{uuid.uuid4().hex}.txt"
    tmp_txt.write_text(text, encoding="utf-8")
    try:
        opts = {
            "name": name,
            "text_file": str(tmp_txt).replace("\\", "/"),
            "x": float(x),
            "y": float(y),
            "size_px": float(size_px),
            "font": font,
            "color_hex": color_hex,
            "justification": justification,
            "leading_px": float(leading_px),
            "tracking": int(tracking),
            "space_after_px": float(space_after_px),
            "box_width": float(box_width),
            "box_height": float(box_height),
            "target_group": target_group,
        }
        body = f"""
        var d = psGetDoc({_js_val(doc_name)});
        var res = psAddTextLayer(d, {_js_val(opts)});
        var l = res.layer;
        return {{
            layer: l.name,
            font_used: res.font_resolved.font,
            font_exact_match: res.font_resolved.exact,
            size_px: {float(size_px)},
            bounds: psLayerBoundsPx(l),
            contents_length: l.textItem.contents.length
        }};
        """
        return _fmt(bridge.run_jsx_structured(body))
    finally:
        try:
            tmp_txt.unlink(missing_ok=True)
        except Exception:
            pass


@mcp.tool()
def ps_add_shape_layer(
    name: str,
    shape_type: str = "rect",
    x: float = 0.0,
    y: float = 0.0,
    width: float = 200.0,
    height: float = 200.0,
    fill_hex: str = "#26A197",
    stroke_only: bool = False,
    stroke_hex: str = "#FC036E",
    stroke_px: float = 4.0,
    stroke_position: str = "center",
    corner_radius: float = 0.0,
    sides: int = 6,
    rotation_deg: float = 0.0,
    points_json: str = "",
    fill_opacity: float = 100.0,
    target_group: str = "",
    doc_name: str = "",
) -> str:
    """Create an editable vector shape layer via ActionManager (`contentLayer`/`solidColorLayer`).

    Supports solid fills as well as stroke-only guide/cutline layers (`stroke_only=True` sets
    `fillOpacity=0` and attaches a crisp `FrFX` stroke).

    Args:
        name: Layer name.
        shape_type: `rect`, `rounded_rect`, `circle` (or `ellipse`), or `polygon`.
        x, y, width, height: Bounding box in px (for `polygon`, inscribed inside this box unless `points_json` is passed).
        fill_hex: Fill hex color.
        stroke_only: If True, hides fill (`fillOpacity=0`) and renders `stroke_hex` at `stroke_px`.
        stroke_hex: Optional stroke hex color (applied when `stroke_only=True` or `stroke_px > 0` and `stroke_hex` non-empty).
        stroke_px: Stroke width in px.
        stroke_position: `center`, `inside`, or `outside`.
        corner_radius: Corner radius in px for `rounded_rect`.
        sides: Number of sides for regular `polygon` (default 6).
        rotation_deg: Rotation in degrees for regular `polygon`.
        points_json: Optional JSON list of `[x, y]` vertices for custom `polygon`.
        fill_opacity: Fill opacity 0..100 (ignored when `stroke_only=True`).
        target_group: Optional group path.
        doc_name: Optional open document name.
    """
    st = shape_type.lower().strip()
    custom_pts: Any = None
    if points_json:
        try:
            custom_pts = json.loads(points_json)
        except json.JSONDecodeError as e:
            return _fmt({"ok": False, "error": f"Invalid points_json: {e}"})

    eff_fill_op = 0.0 if stroke_only else float(fill_opacity)
    apply_stroke = stroke_only or (bool(stroke_hex) and stroke_px > 0)
    stroke_spec = (
        {"hex": stroke_hex or "#FF00FF", "px": float(stroke_px or 4.0), "position": stroke_position, "opacity": 100}
        if apply_stroke
        else None
    )

    body = f"""
    var d = psGetDoc({_js_val(doc_name)});
    var grp = {_js_val(target_group)} ? psEnsureGroup(d, {_js_val(target_group)}) : null;
    var st = {_js_val(st)};
    var x0 = {float(x)}, y0 = {float(y)}, w = {float(width)}, h = {float(height)};
    var x1 = x0 + w, y1 = y0 + h;
    var subpaths = [];
    if (st === "rect") {{
        subpaths.push(psPolySubPath(psRectPts(x0, y0, x1, y1), true));
    }} else if (st === "rounded_rect") {{
        subpaths.push(psRoundedRectSubPath(x0, y0, x1, y1, {float(corner_radius)}));
    }} else if (st === "circle" || st === "ellipse") {{
        subpaths.push(psEllipseSubPath(x0 + w / 2.0, y0 + h / 2.0, w / 2.0, h / 2.0));
    }} else if (st === "polygon") {{
        var customPts = {_js_val(custom_pts)};
        if (customPts && customPts.length >= 3) {{
            subpaths.push(psPolySubPath(customPts, true));
        }} else {{
            var r = Math.min(w, h) / 2.0;
            subpaths.push(psPolySubPath(psRegularPolygonPts(x0 + w / 2.0, y0 + h / 2.0, r, {int(sides)}, {float(rotation_deg)}), true));
        }}
    }} else {{
        throw new Error("Unsupported shape_type: " + st);
    }}
    var l = psCreateShapeLayer(
        d, {_js_val(name)}, subpaths, {_js_val(fill_hex)},
        {_js_val(stroke_spec)}, {eff_fill_op}, grp
    );
    return {{
        layer: l.name,
        shape_type: st,
        stroke_only: {_js_val(bool(stroke_only))},
        bounds: psLayerBoundsPx(l)
    }};
    """
    return _fmt(bridge.run_jsx_structured(body))


@mcp.tool()
def ps_apply_layer_style(
    layer_name: str,
    stroke_hex: str = "",
    stroke_px: float = 0.0,
    stroke_position: str = "outside",
    stroke_opacity: float = 100.0,
    shadow_hex: str = "",
    shadow_distance: float = 8.0,
    shadow_size: float = 16.0,
    shadow_opacity: float = 65.0,
    shadow_angle: float = 135.0,
    shadow_spread: float = 0.0,
    overlay_hex: str = "",
    overlay_opacity: float = 100.0,
    overlay_blend_mode: str = "NORMAL",
    doc_name: str = "",
) -> str:
    """Apply ActionManager Layer Styles (`Lefx`) to a layer: Stroke (`FrFX`), Drop Shadow (`DrSh`), and/or Color Overlay (`SoFi`)."""
    opts: dict[str, Any] = {}
    if stroke_hex and stroke_px > 0:
        opts["stroke"] = {
            "hex": stroke_hex,
            "px": float(stroke_px),
            "position": stroke_position,
            "opacity": float(stroke_opacity),
        }
    if shadow_hex:
        opts["shadow"] = {
            "hex": shadow_hex,
            "distance": float(shadow_distance),
            "size": float(shadow_size),
            "opacity": float(shadow_opacity),
            "angle": float(shadow_angle),
            "spread": float(shadow_spread),
        }
    if overlay_hex:
        opts["color_overlay"] = {
            "hex": overlay_hex,
            "opacity": float(overlay_opacity),
            "blend_mode": overlay_blend_mode,
        }
    if not opts:
        return _fmt({"ok": False, "error": "Specify at least one of stroke_hex+stroke_px, shadow_hex, or overlay_hex."})

    body = f"""
    var d = psGetDoc({_js_val(doc_name)});
    var l = psFindLayer(d, {_js_val(layer_name)});
    if (!l) throw new Error("Layer not found: " + {_js_val(layer_name)});
    psApplyLayerStyle(d, l, {_js_val(opts)});
    return {{ layer: l.name, applied_styles: {_js_val(list(opts.keys()))} }};
    """
    return _fmt(bridge.run_jsx_structured(body))


@mcp.tool()
def ps_load_swatches(aco_path: str, replace_existing: bool = False) -> str:
    """Load an Adobe Photoshop `.aco` swatch file into the Swatches panel.

    Args:
        aco_path: Absolute path to a valid `.aco` swatch file.
        replace_existing: If True, replaces current swatches; if False (default), appends them.
    """
    p = str(Path(aco_path).resolve())
    if not Path(p).exists():
        return _fmt({"ok": False, "error": f"Swatch file not found: {p}"})
    body = f"""
    var loaded = psLoadSwatches({_js_val(p.replace(chr(92), "/"))}, {_js_val(bool(replace_existing))});
    return {{ loaded_aco: loaded, replace_existing: {_js_val(bool(replace_existing))} }};
    """
    return _fmt(bridge.run_jsx_structured(body))


@mcp.tool()
def ps_create_merch_template(
    preset: str,
    doc_name: str = "",
    title: str = "",
    subtitle: str = "",
    theme: str = "rm_gsr_2025",
    save_psd_path: str = "",
    export_png_path: str = "",
    close_after: bool = False,
) -> str:
    """Build a production-ready, 300 DPI layered merch PSD template from a built-in preset.

    Supported presets:
    - `badge_58mm` (58mm tin badge + 6mm wrap bleed = 70x70mm @ 300 DPI)
    - `badge_75mm` (75mm tin badge + 6mm wrap bleed = 87x87mm @ 300 DPI)
    - `standee_150mm` (150mm acrylic standee with CUTLINE, WHITE_INK, base tab)
    - `keychain_60mm` (60mm acrylic keychain with CUTLINE, punch hole, WHITE_INK)
    - `mousepad_900x400` (900x400mm desk mat + 5mm bleed = 910x410mm @ 300 DPI)
    - `poster_a3` (297x420mm + 3mm bleed @ 300 DPI)
    - `poster_a4` (210x297mm + 3mm bleed @ 300 DPI)
    - `tee_a3` (A3 DTF transparent apparel print + WHITE_INK)
    - `sticker_sheet_a5` (A5 kiss-cut sticker sheet with 6-slot CUTLINE + WHITE_INK)
    - `pit_pass_90x130` (90x130mm pit pass credential + lanyard punch slot)

    Themes: `rm_gsr_2025` (default), `rm_arena_dark`, `gsr_tactical_2022`.
    """
    key = preset.lower().strip()
    if key not in MERCH_PRESETS:
        return _fmt({
            "ok": False,
            "error": f"Unknown preset '{preset}'. Available: {', '.join(sorted(MERCH_PRESETS.keys()))}",
        })

    spec = MERCH_PRESETS[key]
    pal = THEMES.get(theme, THEMES["rm_gsr_2025"])
    dpi = float(spec["dpi"])
    bleed_mm = float(spec["bleed_mm"])
    safe_mm = float(spec["safe_mm"])
    trim_w_mm = float(spec["trim_w_mm"])
    trim_h_mm = float(spec["trim_h_mm"])
    total_w_mm = trim_w_mm + 2.0 * bleed_mm
    total_h_mm = trim_h_mm + 2.0 * bleed_mm

    w_px = _mm_to_px(total_w_mm, dpi)
    h_px = _mm_to_px(total_h_mm, dpi)
    bleed_px = _mm_to_px(bleed_mm, dpi)
    safe_inset_px = _mm_to_px(bleed_mm + safe_mm, dpi)
    trim_w_px = w_px - 2 * bleed_px
    trim_h_px = h_px - 2 * bleed_px

    final_doc_name = doc_name or f"Template_{key}_300dpi"
    final_title = title or spec["default_title"]
    final_subtitle = subtitle or spec["default_subtitle"]

    # Write UTF-8 copy payload to temp file so Chinese/Unicode text is 100% safe
    copy_lines = [
        f"TITLE={final_title}",
        f"SUBTITLE={final_subtitle}",
        f"META={int(trim_w_mm)}x{int(trim_h_mm)}MM | BLEED {bleed_mm:g}MM | 300 DPI",
        "SLOT_HINT=REPLACE ART_PLACEHOLDER SMART OBJECT",
        "GUIDE_NOTE=HIDE _GUIDES BEFORE FINAL EXPORT",
    ]
    tmp_copy = Path(tempfile.gettempdir()) / f"psmcp_tpl_{uuid.uuid4().hex}.txt"
    tmp_copy.write_text("\n".join(copy_lines), encoding="utf-8")

    psd_norm = str(Path(save_psd_path).resolve()).replace("\\", "/") if save_psd_path else ""
    png_norm = str(Path(export_png_path).resolve()).replace("\\", "/") if export_png_path else ""

    cfg = {
        "preset": key,
        "doc_name": final_doc_name,
        "w_px": w_px,
        "h_px": h_px,
        "dpi": dpi,
        "bleed_px": bleed_px,
        "safe_inset_px": safe_inset_px,
        "trim_w_px": trim_w_px,
        "trim_h_px": trim_h_px,
        "circular": bool(spec.get("circular")),
        "transparent_bg": bool(spec.get("transparent_bg")),
        "has_cutline": bool(spec.get("has_cutline")),
        "has_white_ink": bool(spec.get("has_white_ink")),
        "standee_tab": bool(spec.get("standee_tab")),
        "keychain_hole": bool(spec.get("keychain_hole")),
        "sticker_grid": bool(spec.get("sticker_grid")),
        "lanyard_slot": bool(spec.get("lanyard_slot")),
        "copy_file": str(tmp_copy).replace("\\", "/"),
        "pal": pal,
        "save_psd_path": psd_norm,
        "export_png_path": png_norm,
        "close_after": bool(close_after),
    }

    body = f"""
    var cfg = {_js_val(cfg)};
    var pal = cfg.pal;
    var W = cfg.w_px, H = cfg.h_px, B = cfg.bleed_px, S = cfg.safe_inset_px;
    var minDim = Math.min(W, H);
    var strokeW = Math.max(2, Math.round(minDim * 0.003));

    // Read UTF-8 copy map
    var rawCopy = psReadUtf8(cfg.copy_file);
    var copy = {{}};
    var lines = rawCopy.split(/\\r?\\n/);
    for (var i = 0; i < lines.length; i++) {{
        var eq = lines[i].indexOf("=");
        if (eq > 0) copy[lines[i].substr(0, eq)] = lines[i].substr(eq + 1);
    }}

    var bgFill = cfg.transparent_bg ? DocumentFill.TRANSPARENT : DocumentFill.WHITE;
    var d = app.documents.add(
        new UnitValue(W, "px"),
        new UnitValue(H, "px"),
        cfg.dpi,
        cfg.doc_name,
        NewDocumentMode.RGB,
        bgFill,
        1.0
    );

    // Add Photoshop ruler guides
    if (B > 0) psAddMarginGuides(d, B);
    if (S > 0) psAddMarginGuides(d, S);
    psAddGuide(d, "V", Math.round(W / 2));
    psAddGuide(d, "H", Math.round(H / 2));

    // Create groups bottom-to-top (each new group is placed above existing ones)
    var gBG = d.layerSets.add(); gBG.name = "BG";
    var gWhite = null;
    if (cfg.has_white_ink) {{
        gWhite = d.layerSets.add(); gWhite.name = "WHITE_INK";
    }}
    var gArt = d.layerSets.add(); gArt.name = "ART";
    var gText = d.layerSets.add(); gText.name = "TEXT";
    var gCut = null;
    if (cfg.has_cutline) {{
        gCut = d.layerSets.add(); gCut.name = "CUTLINE";
    }}
    var gGuides = d.layerSets.add(); gGuides.name = "_GUIDES";

    // Remove default initial empty Background or Layer 1
    for (var bi = d.artLayers.length - 1; bi >= 0; bi--) {{
        try {{
            if (d.artLayers[bi].isBackgroundLayer) {{
                d.artLayers[bi].isBackgroundLayer = false;
            }}
            d.artLayers[bi].remove();
        }} catch (eRm) {{}}
    }}

    // ---- 1. BG Group ----
    if (!cfg.transparent_bg) {{
        psCreateShapeLayer(d, "BG_BASE_FILL", [psPolySubPath(psRectPts(0, 0, W, H), true)], pal.bg, null, 100, gBG);
        if (cfg.circular) {{
            var cx = W / 2.0, cy = H / 2.0;
            var trimR = (W - 2 * B) / 2.0;
            psCreateShapeLayer(d, "BG_ACCENT_RING", [psEllipseSubPath(cx, cy, trimR * 0.96, trimR * 0.96)], pal.bg_alt, {{ hex: pal.primary, px: Math.max(4, Math.round(minDim * 0.008)), position: "inside", opacity: 100 }}, 100, gBG);
            // Diagonal racing stripe across badge
            var stripeH = Math.round(H * 0.12);
            psCreateShapeLayer(d, "BG_RACING_STRIPE", [psPolySubPath([[0, Math.round(H * 0.68)], [W, Math.round(H * 0.56)], [W, Math.round(H * 0.56) + stripeH], [0, Math.round(H * 0.68) + stripeH]], true)], pal.accent, null, 90, gBG);
        }} else if (cfg.preset === "mousepad_900x400") {{
            // Wide tactical desk mat backdrop with diagonal GSR x RM split
            psCreateShapeLayer(d, "BG_RIGHT_PANEL", [psPolySubPath([[Math.round(W * 0.58), 0], [W, 0], [W, H], [Math.round(W * 0.46), H]], true)], pal.bg_alt, null, 100, gBG);
            psCreateShapeLayer(d, "BG_DIAGONAL_SLASH_PRIMARY", [psPolySubPath([[Math.round(W * 0.57), 0], [Math.round(W * 0.59), 0], [Math.round(W * 0.47), H], [Math.round(W * 0.45), H]], true)], pal.primary, null, 100, gBG);
            psCreateShapeLayer(d, "BG_DIAGONAL_SLASH_ACCENT", [psPolySubPath([[Math.round(W * 0.595), 0], [Math.round(W * 0.605), 0], [Math.round(W * 0.485), H], [Math.round(W * 0.475), H]], true)], pal.accent, null, 100, gBG);
            // Top & bottom HUD micro bars inside safe margin
            psCreateShapeLayer(d, "BG_HUD_TOP_BAR", [psPolySubPath(psRectPts(S, S, W - S, S + 28), true)], pal.primary, null, 85, gBG);
            psCreateShapeLayer(d, "BG_HUD_BOTTOM_BAR", [psPolySubPath(psRectPts(S, H - S - 28, W - S, H - S), true)], pal.accent, null, 85, gBG);
        }} else if (cfg.preset === "pit_pass_90x130") {{
            // Pit pass top header block & bottom credential footer
            var hdrH = Math.round(H * 0.21);
            var ftrH = Math.round(H * 0.14);
            psCreateShapeLayer(d, "BG_HEADER_BAND", [psPolySubPath(psRectPts(0, 0, W, hdrH), true)], pal.primary, null, 100, gBG);
            psCreateShapeLayer(d, "BG_HEADER_ACCENT_STRIP", [psPolySubPath(psRectPts(0, hdrH, W, hdrH + Math.round(H * 0.014)), true)], pal.accent, null, 100, gBG);
            psCreateShapeLayer(d, "BG_FOOTER_BAND", [psPolySubPath(psRectPts(0, H - ftrH, W, H), true)], pal.bg_alt, {{ hex: pal.primary, px: 3, position: "inside", opacity: 80 }}, 100, gBG);
            // Side vertical alliance stripe
            psCreateShapeLayer(d, "BG_SIDE_STRIPE", [psPolySubPath(psRectPts(S, hdrH + 40, S + 16, H - ftrH - 30), true)], pal.accent_alt, null, 95, gBG);
        }} else {{
            // Generic poster / sticker sheet clean frame
            psCreateShapeLayer(d, "BG_TOP_BAR", [psPolySubPath(psRectPts(0, 0, W, S + Math.round(H * 0.06)), true)], pal.primary, null, 100, gBG);
            psCreateShapeLayer(d, "BG_ACCENT_LINE", [psPolySubPath(psRectPts(S, H - S - 14, W - S, H - S), true)], pal.accent, null, 100, gBG);
        }}
    }} else {{
        // Transparent BG presets (standee / keychain / tee): add subtle optional reference plate hidden by default
        var refBg = psCreateShapeLayer(d, "BG_PREVIEW_DARK_HIDDEN", [psPolySubPath(psRectPts(0, 0, W, H), true)], pal.bg, null, 100, gBG);
        refBg.visible = false;
    }}

    // ---- 2. ART_PLACEHOLDER Smart Object & WHITE_INK / CUTLINE ----
    var artX0, artY0, artX1, artY1;
    if (cfg.circular) {{
        var rArt = Math.round((W - 2 * S) * 0.42);
        artX0 = Math.round(W / 2 - rArt);
        artY0 = Math.round(H / 2 - rArt * 1.08);
        artX1 = Math.round(W / 2 + rArt);
        artY1 = Math.round(H / 2 + rArt * 0.62);
        var maskShape = psCreateShapeLayer(d, "ART_MASK_CIRCLE", [psEllipseSubPath(W / 2, H / 2, (W - 2 * S) * 0.47, (H - 2 * S) * 0.47)], pal.placeholder, {{ hex: pal.accent_alt, px: strokeW, position: "inside", opacity: 70 }}, 100, gArt);
        psCreatePlaceholderSO(d, "ART_PLACEHOLDER", artX0, artY0, artX1, artY1, pal.placeholder, true, gArt);
    }} else if (cfg.preset === "standee_150mm") {{
        var tabW = psMmToPx(42, cfg.dpi);
        var tabH = psMmToPx(8, cfg.dpi);
        artX0 = S + Math.round(W * 0.04);
        artY0 = S + Math.round(H * 0.03);
        artX1 = W - S - Math.round(W * 0.04);
        artY1 = H - S - tabH - Math.round(H * 0.12);
        var cutRad = Math.round(minDim * 0.08);
        if (gWhite) {{
            psCreateShapeLayer(d, "WHITE_INK_SILHOUETTE", [psRoundedRectSubPath(artX0 - 16, artY0 - 16, artX1 + 16, artY1 + 16, cutRad)], pal.white_ink, null, 100, gWhite);
            psCreateShapeLayer(d, "WHITE_INK_BASE_TAB", [psPolySubPath(psRectPts(Math.round((W - tabW) / 2), artY1 + 10, Math.round((W + tabW) / 2), artY1 + 10 + tabH), true)], pal.white_ink, null, 100, gWhite);
        }}
        var maskStandee = psCreateShapeLayer(d, "ART_SILHOUETTE_FRAME", [psRoundedRectSubPath(artX0, artY0, artX1, artY1, cutRad * 0.85)], pal.bg_alt, {{ hex: pal.primary, px: Math.max(4, strokeW * 2), position: "inside", opacity: 100 }}, 100, gArt);
        psCreatePlaceholderSO(d, "ART_PLACEHOLDER", artX0 + 24, artY0 + 24, artX1 - 24, artY1 - 24, pal.placeholder, true, gArt);
        if (gCut) {{
            psCreateShapeLayer(d, "CUTLINE_OUTER_CONTOUR", [psRoundedRectSubPath(B, B, W - B, artY1 + 42, cutRad + 20)], pal.cutline, {{ hex: pal.cutline, px: Math.max(3, strokeW), position: "center", opacity: 100 }}, 0, gCut);
            psCreateShapeLayer(d, "CUTLINE_BASE_TAB", [psPolySubPath(psRectPts(Math.round((W - tabW) / 2), artY1 + 42, Math.round((W + tabW) / 2), artY1 + 42 + tabH), true)], pal.cutline, {{ hex: pal.cutline, px: Math.max(3, strokeW), position: "center", opacity: 100 }}, 0, gCut);
        }}
    }} else if (cfg.preset === "keychain_60mm") {{
        var holeR = psMmToPx(1.75, cfg.dpi);
        var holeCy = B + psMmToPx(5, cfg.dpi);
        artX0 = S + 20; artY0 = holeCy + holeR + 28;
        artX1 = W - S - 20; artY1 = H - S - 20;
        var kRad = Math.round(minDim * 0.12);
        if (gWhite) {{
            psCreateShapeLayer(d, "WHITE_INK_BACKING", [psRoundedRectSubPath(artX0 - 12, artY0 - 12, artX1 + 12, artY1 + 12, kRad)], pal.white_ink, null, 100, gWhite);
        }}
        psCreatePlaceholderSO(d, "ART_PLACEHOLDER", artX0, artY0, artX1, artY1, pal.placeholder, false, gArt);
        if (gCut) {{
            psCreateShapeLayer(d, "CUTLINE_OUTER", [psRoundedRectSubPath(B, B, W - B, H - B, kRad + 16)], pal.cutline, {{ hex: pal.cutline, px: 3, position: "center", opacity: 100 }}, 0, gCut);
            psCreateShapeLayer(d, "CUTLINE_KEYRING_HOLE", [psEllipseSubPath(W / 2, holeCy, holeR, holeR)], pal.cutline, {{ hex: pal.cutline, px: 3, position: "center", opacity: 100 }}, 0, gCut);
        }}
    }} else if (cfg.preset === "mousepad_900x400") {{
        // Large hero artwork panel on right + secondary emblem zone on left
        artX0 = Math.round(W * 0.50);
        artY0 = S + 140;
        artX1 = W - S - 120;
        artY1 = H - S - 140;
        var artFrame = psCreateShapeLayer(d, "ART_HERO_FRAME", [psRoundedRectSubPath(artX0, artY0, artX1, artY1, 60)], pal.placeholder, {{ hex: pal.primary, px: 10, position: "inside", opacity: 90 }}, 100, gArt);
        psCreatePlaceholderSO(d, "ART_PLACEHOLDER", artX0 + 20, artY0 + 20, artX1 - 20, artY1 - 20, pal.placeholder, true, gArt);
        // Secondary left emblem slot
        var embSize = Math.round(H * 0.24);
        var embX0 = S + 160;
        var embY0 = S + 220;
        psCreateShapeLayer(d, "TEAM_EMBLEM_HEX_FRAME", [psPolySubPath(psRegularPolygonPts(embX0 + embSize / 2, embY0 + embSize / 2, embSize / 2, 6, 0), true)], pal.bg_alt, {{ hex: pal.accent, px: 10, position: "inside", opacity: 100 }}, 100, gArt);
        psCreatePlaceholderSO(d, "TEAM_LOGO_PLACEHOLDER", embX0 + 40, embY0 + 40, embX0 + embSize - 40, embY0 + embSize - 40, pal.placeholder, true, gArt);
    }} else if (cfg.preset === "pit_pass_90x130") {{
        // Lanyard slot at top center (14x4mm)
        var slotW = psMmToPx(14, cfg.dpi);
        var slotH = psMmToPx(4, cfg.dpi);
        var slotY0 = B + psMmToPx(6, cfg.dpi);
        if (gCut) {{
            psCreateShapeLayer(d, "CUTLINE_LANYARD_SLOT", [psRoundedRectSubPath(Math.round((W - slotW) / 2), slotY0, Math.round((W + slotW) / 2), slotY0 + slotH, Math.round(slotH / 2))], pal.cutline, {{ hex: pal.cutline, px: 3, position: "center", opacity: 100 }}, 0, gCut);
        }}
        artX0 = S + 44;
        artY0 = Math.round(H * 0.26);
        artX1 = W - S - 24;
        artY1 = Math.round(H * 0.72);
        psCreateShapeLayer(d, "ART_PORTRAIT_FRAME", [psRoundedRectSubPath(artX0, artY0, artX1, artY1, 24)], pal.bg_alt, {{ hex: pal.primary, px: 5, position: "inside", opacity: 100 }}, 100, gArt);
        psCreatePlaceholderSO(d, "ART_PLACEHOLDER", artX0 + 14, artY0 + 14, artX1 - 14, artY1 - 14, pal.placeholder, true, gArt);
    }} else if (cfg.preset === "sticker_sheet_a5") {{
        artX0 = S + 20; artY0 = S + Math.round(H * 0.14);
        artX1 = W - S - 20; artY1 = H - S - Math.round(H * 0.08);
        psCreatePlaceholderSO(d, "ART_PLACEHOLDER", artX0, artY0, artX1, artY1, pal.placeholder, false, gArt);
        // 2x3 kiss-cut sticker grid
        var cols = 2, rows = 3, gap = 48;
        var cellW = Math.floor(((artX1 - artX0) - gap * (cols - 1)) / cols);
        var cellH = Math.floor(((artY1 - artY0) - gap * (rows - 1)) / rows);
        var idx = 1;
        for (var r = 0; r < rows; r++) {{
            for (var c = 0; c < cols; c++) {{
                var cx0 = artX0 + c * (cellW + gap);
                var cy0 = artY0 + r * (cellH + gap);
                if (gWhite) {{
                    psCreateShapeLayer(d, "WHITE_INK_SLOT_" + idx, [psRoundedRectSubPath(cx0 + 8, cy0 + 8, cx0 + cellW - 8, cy0 + cellH - 8, 36)], pal.white_ink, null, 100, gWhite);
                }}
                if (gCut) {{
                    psCreateShapeLayer(d, "CUTLINE_KISSCUT_" + idx, [psRoundedRectSubPath(cx0, cy0, cx0 + cellW, cy0 + cellH, 40)], pal.cutline, {{ hex: pal.cutline, px: 3, position: "center", opacity: 100 }}, 0, gCut);
                }}
                idx++;
            }}
        }}
    }} else {{
        artX0 = S + 40; artY0 = S + Math.round(H * 0.16);
        artX1 = W - S - 40; artY1 = H - S - Math.round(H * 0.22);
        if (gWhite) {{
            psCreateShapeLayer(d, "WHITE_INK_UNDERBASE", [psRoundedRectSubPath(artX0, artY0, artX1, artY1, 24)], pal.white_ink, null, 100, gWhite);
        }}
        psCreatePlaceholderSO(d, "ART_PLACEHOLDER", artX0, artY0, artX1, artY1, pal.placeholder, false, gArt);
    }}

    // ---- 3. TEXT Group (Strictly inside safe area, 300 DPI pt-sized) ----
    if (cfg.circular) {{
        var tSize = Math.max(28, Math.round(minDim * 0.056));
        var sSize = Math.max(20, Math.round(minDim * 0.030));
        psAddTextLayer(d, {{
            name: "TITLE_MAIN", text: copy["TITLE"] || "RM x GSR",
            x: Math.round(W / 2), y: Math.round(H * 0.69),
            size_px: tSize, font: "Bahnschrift-Bold", color_hex: pal.text_main,
            justification: "CENTER", target_group: "TEXT"
        }});
        psAddTextLayer(d, {{
            name: "SUBTITLE_INFO", text: copy["SUBTITLE"] || "BADGE",
            x: Math.round(W / 2), y: Math.round(H * 0.77),
            size_px: sSize, font: "NotoSansSC-Medium", color_hex: pal.text_muted,
            justification: "CENTER", target_group: "TEXT"
        }});
    }} else if (cfg.preset === "mousepad_900x400") {{
        var mpX = S + 160;
        var mpMaxW = Math.round(W * 0.42) - mpX;
        psAddTextLayer(d, {{
            name: "TITLE_MAIN", text: copy["TITLE"] || "ROBOMASTER x GSR",
            x: mpX, y: Math.round(H * 0.48),
            size_px: 220, font: "Bahnschrift-Bold", color_hex: pal.text_main,
            justification: "LEFT", leading_px: 245, tracking: 30,
            box_width: mpMaxW, box_height: 540, target_group: "TEXT"
        }});
        psAddTextLayer(d, {{
            name: "SUBTITLE_INFO", text: copy["SUBTITLE"] || "DESK MAT 900x400MM",
            x: mpX, y: Math.round(H * 0.72),
            size_px: 88, font: "NotoSansSC-Medium", color_hex: pal.primary,
            justification: "LEFT", tracking: 40,
            box_width: mpMaxW, box_height: 220, target_group: "TEXT"
        }});
        psAddTextLayer(d, {{
            name: "SPEC_FOOTER", text: copy["META"] || "900x400MM | 300 DPI",
            x: mpX, y: Math.round(H * 0.84),
            size_px: 56, font: "Bahnschrift-SemiBold", color_hex: pal.text_muted,
            justification: "LEFT", tracking: 60, target_group: "TEXT"
        }});
    }} else if (cfg.preset === "pit_pass_90x130") {{
        psAddTextLayer(d, {{
            name: "PASS_HEADER_TITLE", text: copy["TITLE"] || "PIT ACCESS PASS",
            x: Math.round(W / 2), y: B + psMmToPx(12.5, cfg.dpi),
            size_px: 64, font: "Bahnschrift-Bold", color_hex: pal.text_main,
            justification: "CENTER", tracking: 40, target_group: "TEXT"
        }});
        psAddTextLayer(d, {{
            name: "PASS_SUBTITLE", text: copy["SUBTITLE"] || "ROBOMASTER x GSR",
            x: Math.round(W / 2), y: B + psMmToPx(20.5, cfg.dpi),
            size_px: 28, font: "NotoSansSC-Bold", color_hex: pal.bg,
            justification: "CENTER", tracking: 30, target_group: "TEXT"
        }});
        psAddTextLayer(d, {{
            name: "MEMBER_NAME_SLOT", text: "CREW MEMBER // ID-001",
            x: S + 44, y: Math.round(H * 0.755),
            size_px: 44, font: "NotoSansSC-Black", color_hex: pal.text_main,
            justification: "LEFT", target_group: "TEXT"
        }});
        psAddTextLayer(d, {{
            name: "ROLE_TAG_SLOT", text: "ROLE: MECHANIC / DESIGN / PIT CREW",
            x: S + 44, y: Math.round(H * 0.805),
            size_px: 26, font: "Bahnschrift-SemiBold", color_hex: pal.accent_alt,
            justification: "LEFT", tracking: 30, target_group: "TEXT"
        }});
        psAddTextLayer(d, {{
            name: "SPEC_FOOTER", text: copy["META"] || "90x130MM | 300 DPI",
            x: Math.round(W / 2), y: H - S - 58,
            size_px: 24, font: "Bahnschrift-Regular", color_hex: pal.text_muted,
            justification: "CENTER", tracking: 40, target_group: "TEXT"
        }});
    }} else if (cfg.preset === "standee_150mm") {{
        psAddTextLayer(d, {{
            name: "STANDEE_NAMEPLATE", text: copy["TITLE"] || "RACING UNIT 01",
            x: Math.round(W / 2), y: artY1 - Math.round(H * 0.08),
            size_px: 58, font: "Bahnschrift-Bold", color_hex: pal.text_main,
            justification: "CENTER", tracking: 40, target_group: "TEXT"
        }});
        psAddTextLayer(d, {{
            name: "STANDEE_SUBTITLE", text: copy["SUBTITLE"] || "150MM ACRYLIC STANDEE",
            x: Math.round(W / 2), y: artY1 - Math.round(H * 0.035),
            size_px: 28, font: "NotoSansSC-Medium", color_hex: pal.primary,
            justification: "CENTER", target_group: "TEXT"
        }});
    }} else {{
        var genTitlePx = Math.max(36, Math.round(minDim * 0.045));
        var genSubPx = Math.max(24, Math.round(minDim * 0.022));
        psAddTextLayer(d, {{
            name: "TITLE_MAIN", text: copy["TITLE"] || "ROBOMASTER x GSR",
            x: S + 24, y: S + 24,
            size_px: genTitlePx, font: "Bahnschrift-Bold", color_hex: pal.text_main,
            justification: "LEFT", target_group: "TEXT"
        }});
        psAddTextLayer(d, {{
            name: "SUBTITLE_INFO", text: copy["SUBTITLE"] || "PRINT TEMPLATE",
            x: S + 24, y: H - S - genSubPx - 32,
            size_px: genSubPx, font: "NotoSansSC-Medium", color_hex: pal.text_muted,
            justification: "LEFT", target_group: "TEXT"
        }});
    }}

    // ---- 4. Hidden _GUIDES Group ----
    if (cfg.circular) {{
        var gCx = W / 2.0, gCy = H / 2.0;
        psCreateShapeLayer(d, "GUIDE_BLEED_CIRCLE", [psEllipseSubPath(gCx, gCy, W / 2.0 - 2, H / 2.0 - 2)], pal.guide_bleed, {{ hex: pal.guide_bleed, px: strokeW, position: "inside", opacity: 90 }}, 0, gGuides);
        psCreateShapeLayer(d, "GUIDE_TRIM_CIRCLE", [psEllipseSubPath(gCx, gCy, (W - 2 * B) / 2.0, (H - 2 * B) / 2.0)], pal.guide_trim, {{ hex: pal.guide_trim, px: strokeW, position: "center", opacity: 95 }}, 0, gGuides);
        psCreateShapeLayer(d, "GUIDE_SAFE_CIRCLE", [psEllipseSubPath(gCx, gCy, (W - 2 * S) / 2.0, (H - 2 * S) / 2.0)], pal.guide_safe, {{ hex: pal.guide_safe, px: strokeW, position: "center", opacity: 95 }}, 0, gGuides);
    }} else {{
        if (B > 0) {{
            psCreateShapeLayer(d, "GUIDE_BLEED_BOX", [psPolySubPath(psRectPts(0, 0, W, H), true)], pal.guide_bleed, {{ hex: pal.guide_bleed, px: strokeW, position: "inside", opacity: 85 }}, 0, gGuides);
            psCreateShapeLayer(d, "GUIDE_TRIM_BOX", [psPolySubPath(psRectPts(B, B, W - B, H - B), true)], pal.guide_trim, {{ hex: pal.guide_trim, px: strokeW, position: "center", opacity: 95 }}, 0, gGuides);
        }}
        if (S > 0) {{
            psCreateShapeLayer(d, "GUIDE_SAFE_BOX", [psPolySubPath(psRectPts(S, S, W - S, H - S), true)], pal.guide_safe, {{ hex: pal.guide_safe, px: strokeW, position: "center", opacity: 95 }}, 0, gGuides);
        }}
    }}
    gGuides.visible = false;

    // ---- 5. Run QA + Optional Save & Export ----
    var qa = psQaAudit(d, S, 4);
    var savedPsd = null;
    var exportedPng = null;
    if (cfg.save_psd_path) {{
        savedPsd = psSavePsd(d, cfg.save_psd_path);
    }}
    if (cfg.export_png_path) {{
        exportedPng = psExportImage(d, cfg.export_png_path, "PNG", 10, true);
    }}
    var tree = psWalkLayers(d, "");
    if (cfg.close_after) {{
        d.close(SaveOptions.DONOTSAVECHANGES);
    }}
    return {{
        preset: cfg.preset,
        document: cfg.doc_name,
        width_px: W,
        height_px: H,
        width_mm: psPxToMm(W, cfg.dpi),
        height_mm: psPxToMm(H, cfg.dpi),
        dpi: cfg.dpi,
        bleed_px: B,
        safe_inset_px: S,
        saved_psd: savedPsd,
        exported_png: exportedPng,
        qa: qa,
        top_level_groups: tree.length
    }};
    """
    try:
        res = bridge.run_jsx_structured(body, timeout=300.0)
        return _fmt(res)
    finally:
        try:
            tmp_copy.unlink(missing_ok=True)
        except Exception:
            pass


@mcp.tool()
def ps_run_jsx(jsx_code: str, include_lib: bool = True) -> str:
    """Execute custom ES3 ExtendScript (JSX) inside Adobe Photoshop 2025 with DialogModes.NO.

    When `include_lib=True`, all helpers from `jsx_lib.jsx` (`psGetDoc`, `psPX`, `psCreateShapeLayer`,
    `psApplyLayerStyle`, `psToJson`, etc.) are pre-loaded and the code runs inside a function where
    `return <value>;` is serialized back as JSON.
    """
    return _fmt(bridge.run_jsx_raw(jsx_code, include_lib=include_lib))


def _audit_png_pixels(png_path: str, safe_margin_px: int = 0) -> dict[str, Any]:
    """Perform numerical pixel audit on an exported PNG proof."""
    p = Path(png_path)
    if not p.exists():
        return {"ok": False, "error": f"PNG not found: {png_path}"}
    im = Image.open(p)
    mode = im.mode
    w, h = im.size
    has_alpha = "A" in mode
    dpi_info = im.info.get("dpi")
    rgb = im.convert("RGB")
    arr = np.asarray(rgb, dtype=np.uint8)

    # Sample down very large images (e.g. 10748x4843 mousepad) for fast stats
    step = max(1, int(max(w, h) // 2000))
    sub = arr[::step, ::step, :]
    mean_rgb = [round(float(sub[:, :, c].mean()), 1) for c in range(3)]
    std_rgb = [round(float(sub[:, :, c].std()), 1) for c in range(3)]
    is_blank = max(std_rgb) < 1.5

    result: dict[str, Any] = {
        "ok": True,
        "path": str(p),
        "file_size_bytes": p.stat().st_size,
        "width_px": w,
        "height_px": h,
        "mode": mode,
        "has_alpha": has_alpha,
        "png_dpi_metadata": [round(float(x), 1) for x in dpi_info] if dpi_info else None,
        "mean_rgb": mean_rgb,
        "std_rgb": std_rgb,
        "looks_blank": is_blank,
    }

    if has_alpha:
        alpha = np.asarray(im.getchannel("A"), dtype=np.uint8)[::step, ::step]
        result["transparent_pixel_ratio"] = round(float((alpha < 10).mean()), 4)
        result["opaque_pixel_ratio"] = round(float((alpha > 245).mean()), 4)

    if safe_margin_px > 0 and safe_margin_px * 2 < min(w, h):
        sm = max(1, safe_margin_px // step)
        sh, sw, _ = sub.shape
        lum = 0.2126 * sub[:, :, 0] + 0.7152 * sub[:, :, 1] + 0.0722 * sub[:, :, 2]
        mask = np.ones((sh, sw), dtype=bool)
        mask[sm : sh - sm, sm : sw - sm] = False
        bright_in_margin = float((lum[mask] > 180).mean())
        result["margin_bright_pixel_ratio"] = round(bright_in_margin, 4)

    return result


@mcp.tool()
def ps_qa_check(
    safe_margin_px: float = 0.0,
    tolerance_px: float = 4.0,
    png_path: str = "",
    doc_name: str = "",
) -> str:
    """Run print-readiness QA on the active/named Photoshop document and optional exported PNG.

    Checks resolution (>= 300 DPI), color mode, canvas dimensions (px & mm), and whether all
    visible TEXT and SMART_OBJECT layers sit inside `safe_margin_px` (ignoring `_GUIDES`, `BG`,
    `CUTLINE`, `WHITE_INK`). When `png_path` is provided, also runs a PIL/numpy pixel audit.
    """
    body = f"""
    var d = psGetDoc({_js_val(doc_name)});
    return psQaAudit(d, {float(safe_margin_px)}, {float(tolerance_px)});
    """
    res = bridge.run_jsx_structured(body)
    if png_path:
        res["png_audit"] = _audit_png_pixels(png_path, int(round(safe_margin_px)))
    return _fmt(res)


if __name__ == "__main__":
    mcp.run(transport="stdio")
