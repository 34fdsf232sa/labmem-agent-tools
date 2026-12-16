# merch-tools-mcp

Local stdio FastMCP server connecting non-Photoshop merchandise design workflows for the **RoboMaster × GOODSMILE RACING (Racing Miku)** toolchain.

## Runtime & Launch Command

- **Python**: `C:\Python314\python.exe` (or any Python 3.11+ with `mcp`, `Pillow`, `numpy`)
- **Server Script**: `<path/to/labmem-agent-tools>/mcp/merch-tools-mcp/server.py`
- **Optional Env Vars**:
  - `MERCH_WORKSPACE_ROOT` / `MERCH_PREP_DIR`: local workspace and `07_Merch_Design_Prep` directory (for `asset_inventory.json` and `master_palettes.json`)
  - `MERCH_TOOLS_DIR`: output directory for generated dielines and exported palettes
  - `CSP_ROOT`: custom CLIP STUDIO PAINT installation directory (defaults to `C:\Program Files\CELSYS\CLIP STUDIO 1.5`)
- **Transport**: `stdio` (`mcp.server.fastmcp.FastMCP`)

```json
{
  "merch-tools": {
    "command": "C:\\Python314\\python.exe",
    "args": [
      "<path/to/labmem-agent-tools>/mcp/merch-tools-mcp/server.py"
    ],
    "env": {
      "MERCH_WORKSPACE_ROOT": "<path/to/merch-workspace>"
    }
  }
}
```

## Tools Reference

| Tool | Purpose | Key Parameters |
| --- | --- | --- |
| `merch_search_assets` | Search `07_Merch_Design_Prep\asset_inventory.json` by folder/category, year, minimum resolution, keyword, and quality flags | `category`, `year`, `min_resolution`, `keyword`, `exclude_low_res`, `exclude_duplicates`, `limit` |
| `merch_list_palettes` | Inspect consolidated master palettes from `07_Merch_Design_Prep\master_palettes.json` | `palettes_path`, `include_swatches` |
| `merch_export_palette` | Export any palette group (or `master`/`all`) to `.aco` (Photoshop v1+v2), `.gpl` (GIMP/CSP), `.css`, or Figma W3C `design_tokens.json` | `palette_name`, `format` (`aco`/`gpl`/`css`/`w3c`), `output_path` |
| `merch_generate_dieline_svg` | Generate mm-accurate vector SVG dielines with `BLEED_AREA`, `TRIM_LINE`, `SAFE_AREA`, `WHITE_INK_GUIDE`, `SPECIAL_FEATURES`, and `DIMENSIONS_AND_SPECS` layers | `preset` (`badge_58mm`, `badge_75mm`, `standee_150mm`, `keychain_60mm`, `mousepad_900x400`, `pit_pass_90x130`, `sticker_sheet_a5`, `custom`), `output_path` |
| `merch_preflight_check` | Validate PNG/JPG/TIFF/PSD print readiness (exact PSD header + 8BIM ResolutionInfo DPI parsing, target mm effective DPI, aspect ratio, bleed coverage, alpha/transparency, color stats) | `file_path`, `preset`, `target_width_mm`, `target_height_mm`, `bleed_mm`, `min_dpi`, `require_transparency` |
| `merch_build_moodboard` | Compose a labeled dark-studio grid contact sheet PNG with optional bottom hex swatch strip | `image_paths`, `output_path`, `title`, `palette_hexes`, `palette_name`, `columns`, `tile_width`, `tile_height`, `labels` |
| `merch_open_in_csp` | Check CLIP STUDIO PAINT 1.5 installation path or cleanly open a `.psd`/`.clip`/`.png` file in a detached process | `file_path`, `check_only` |

## Automated Smoke Test

```powershell
C:\Python314\python.exe <path/to/labmem-agent-tools>/mcp/merch-tools-mcp/test_smoke.py
```

The smoke test exercises a real MCP stdio JSON-RPC session (`initialize` → `notifications/initialized` → `tools/list` → live calls to all 7 tools) without opening any GUI windows.
