# Adobe Photoshop 2025 Local MCP Server (`photoshop-mcp`)

A production-grade stdio [Model Context Protocol (MCP)](https://modelcontextprotocol.io) server that drives local **Adobe Photoshop 2025** on Windows via COM (`Photoshop.Application`) and a strict ES3 ExtendScript helper library (`jsx_lib.jsx`).

## Files

- `server.py` — FastMCP stdio server exposing 18 structured Photoshop tools.
- `jsx_lib.jsx` — Reusable ES3 ExtendScript helper library (ASCII-only, JSON serialization, 300 DPI pt sizing, vector shapes, ActionManager layer styles, Smart Objects, swatch loader, QA audit).
- `test_smoke.py` — Automated end-to-end verification of MCP stdio handshake (`initialize` + `tools/list`) and live Photoshop 2025 COM tool execution.

## Prerequisites

- Windows with Adobe Photoshop 2025 installed (default: `C:\Program Files\Adobe\Adobe Photoshop 2025\Photoshop.exe`; override via `PHOTOSHOP_EXE` env var).
- Python 3.14 (`C:\Python314\python.exe`) with `mcp`, `pywin32`, `Pillow`, `numpy`.

## MCP Client Configuration (Stdio)

```json
{
  "photoshop": {
    "command": "C:\\Python314\\python.exe",
    "args": [
      "<path/to/labmem-agent-tools>/mcp/photoshop-mcp/server.py"
    ]
  }
}
```

## Tool Reference (18 Tools)

| Tool | Description |
|---|---|
| `ps_status` | Check whether Photoshop 2025 is running (optionally launching it detached), returning version, active doc, and open docs. |
| `ps_list_fonts` | Search/list installed Photoshop PostScript font names (`postScriptName`, `name`, `family`, `style`). |
| `ps_list_documents` | List all currently open documents with px/mm dimensions, DPI, and color mode. |
| `ps_get_document_info` | Inspect active/named document metadata, ruler guides, and full recursive layer tree (bounds, kind, visibility, opacity, blend mode, clipping, text). |
| `ps_create_document` | Create a document by `width_px`/`height_px` or `width_mm`/`height_mm` + `dpi`, RGB/CMYK/Grayscale, optional `bleed_mm` & `safe_margin_mm` guides + hidden `_GUIDES` group. |
| `ps_open_document` | Open a local PSD/PSB/PNG/JPG/TIFF/PDF file with `DialogModes.NO`. |
| `ps_save_document` | Save active/named document as layered PSD (with optional `close_after`). |
| `ps_export_image` | Export PNG, JPG, TIFF, or PDF (auto-hides `_GUIDES` and auto-converts CMYK→RGB for PNG). |
| `ps_manage_layer` | `create_group`, `rename`, `delete`, `set_visibility`, `set_opacity`, `set_blend_mode`, `move_to`, `scale`, `clip_to_below`, `reorder`. |
| `ps_place_image` | Place a local image as a Smart Object and fit/position (`contain`/`cover`/`stretch`/`none`) into a target box. |
| `ps_replace_smart_object` | Non-destructively replace contents of a named Smart Object (`placedLayerReplaceContents`). |
| `ps_add_text_layer` | Create live editable text (point or paragraph box) via temp UTF-8 file (Chinese/Unicode safe) with exact 300 DPI `UnitValue(n*72/doc.resolution, "pt")` sizing. |
| `ps_add_shape_layer` | Create editable vector shapes (`rect`, `rounded_rect`, `circle`, `polygon`) as solid fills or stroke-only guides/cutlines via ActionManager. |
| `ps_apply_layer_style` | Apply ActionManager Layer Styles (`Lefx`): Stroke (`FrFX`), Drop Shadow (`DrSh`), Color Overlay (`SoFi`). |
| `ps_load_swatches` | Load/append an Adobe `.aco` swatch file into Photoshop's Swatches panel. |
| `ps_create_merch_template` | Generate print-ready 300 DPI layered merch PSD templates with `BG`, `ART`/`ART_PLACEHOLDER` Smart Object, `TEXT`, `WHITE_INK`/`CUTLINE` where applicable, and hidden `_GUIDES`. |
| `ps_run_jsx` | Safe ES3 ExtendScript escape hatch running with `DialogModes.NO` and preloaded `jsx_lib.jsx`. |
| `ps_qa_check` | Audit document DPI (>= 300), safe-area bounds of visible text/Smart Objects, and optional PIL/numpy PNG pixel checks. |

## Built-in Merch Template Presets (`ps_create_merch_template`)

| Preset | Trim Size | Bleed (per side) | Canvas @ 300 DPI | Special Layers |
|---|---|---|---|---|
| `badge_58mm` | 58 × 58 mm | 6 mm | 827 × 827 px (70 × 70 mm) | Circular mask + safe circle `_GUIDES` |
| `badge_75mm` | 75 × 75 mm | 6 mm | 1028 × 1028 px (87 × 87 mm) | Circular mask + safe circle `_GUIDES` |
| `standee_150mm` | 100 × 150 mm | 5 mm | 1299 × 1890 px (110 × 160 mm) | Transparent BG, `WHITE_INK`, `CUTLINE` + base tab |
| `keychain_60mm` | 60 × 60 mm | 5 mm | 827 × 827 px (70 × 70 mm) | Transparent BG, `WHITE_INK`, `CUTLINE` + punch hole |
| `mousepad_900x400` | 900 × 400 mm | 5 mm | 10748 × 4843 px (910 × 410 mm) | 15 mm stitched-edge safe zone, hero + emblem Smart Objects |
| `poster_a3` | 297 × 420 mm | 3 mm | 3579 × 5031 px (303 × 426 mm) | Print poster grid + bleed/trim/safe `_GUIDES` |
| `poster_a4` | 210 × 297 mm | 3 mm | 2551 × 3579 px (216 × 303 mm) | Print poster grid + bleed/trim/safe `_GUIDES` |
| `tee_a3` | 297 × 420 mm | 0 mm | 3508 × 4961 px | Transparent BG + `WHITE_INK` DTF underbase |
| `sticker_sheet_a5` | 148 × 210 mm | 3 mm | 1819 × 2551 px (154 × 216 mm) | 2×3 kiss-cut `CUTLINE` + `WHITE_INK` slots |
| `pit_pass_90x130` | 90 × 130 mm | 3 mm | 1134 × 1606 px (96 × 136 mm) | Top lanyard punch `CUTLINE` + crew HUD layout |

## Running Tests

```powershell
& "C:\Python314\python.exe" "<path/to/labmem-agent-tools>/mcp/photoshop-mcp/test_smoke.py"
```
