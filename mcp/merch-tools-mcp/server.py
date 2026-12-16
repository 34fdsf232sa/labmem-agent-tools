#!/usr/bin/env python3
"""
merch-tools-mcp: FastMCP stdio server for RoboMaster x GOODSMILE RACING (GSR)
merchandise design workflows (non-Photoshop local toolchain integration).

Tools exposed:
  - merch_search_assets
  - merch_list_palettes
  - merch_export_palette
  - merch_generate_dieline_svg
  - merch_preflight_check
  - merch_build_moodboard
  - merch_open_in_csp
"""

from __future__ import annotations

import datetime
import json
import math
import os
import re
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import numpy as np
from mcp.server.fastmcp import FastMCP
from PIL import Image, ImageDraw, ImageFont, ImageOps

# ---------------------------------------------------------------------------
# Workspace & Tool Paths
# ---------------------------------------------------------------------------

WORKSPACE_ROOT = Path(os.environ.get("MERCH_WORKSPACE_ROOT", ".")).resolve()
PREP_DIR = Path(os.environ.get("MERCH_PREP_DIR", str(WORKSPACE_ROOT / "07_Merch_Design_Prep")))
TOOLS_DIR = Path(os.environ.get("MERCH_TOOLS_DIR", str(WORKSPACE_ROOT / "08_Tools_And_MCP")))
DEFAULT_INVENTORY_PATH = PREP_DIR / "asset_inventory.json"
DEFAULT_PALETTES_PATH = PREP_DIR / "master_palettes.json"
DEFAULT_DIELINES_DIR = TOOLS_DIR / "dielines"

_CSP_ROOT = Path(os.environ.get("CSP_ROOT", r"C:\Program Files\CELSYS\CLIP STUDIO 1.5"))
CSP_CANDIDATE_PATHS = [
    _CSP_ROOT / "CLIP STUDIO 1.5" / "CLIP STUDIO PAINT" / "CLIPStudioPaint.exe",
    _CSP_ROOT / "CLIP STUDIO PAINT" / "CLIPStudioPaint.exe",
    Path(r"C:\Program Files\CELSYS\CLIP STUDIO 1.5\CLIP STUDIO PAINT\CLIPStudioPaint.exe"),
]
CSP_HUB_CANDIDATE_PATHS = [
    _CSP_ROOT / "CLIP STUDIO 1.5" / "CLIP STUDIO" / "CLIPStudio.exe",
    _CSP_ROOT / "CLIP STUDIO" / "CLIPStudio.exe",
]
CSP_SUPPORTED_EXTS = {".psd", ".psb", ".clip", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".tga"}

MM_PER_INCH = 25.4


# ---------------------------------------------------------------------------
# Merch Specification Presets (Single Source of Truth)
# ---------------------------------------------------------------------------

MERCH_PRESETS: dict[str, dict[str, Any]] = {
    "badge_58mm": {
        "name": "58mm Tinplate Badge (58mm 馬口鐵徽章 / 吧唧)",
        "shape": "circle",
        "trim_w_mm": 58.0,
        "trim_h_mm": 58.0,
        "bleed_mm": 6.0,       # 6mm wrap-around edge -> 70mm full bleed diameter
        "safe_mm": 3.0,        # 52mm safe face diameter
        "recommended_dpi": 300,
        "require_transparency": False,
        "notes": "58mm finished face; 70mm outer wrap bleed; keep logos/text inside 52mm safe circle.",
    },
    "badge_75mm": {
        "name": "75mm Tinplate Badge (75mm 馬口鐵徽章 / 大吧唧)",
        "shape": "circle",
        "trim_w_mm": 75.0,
        "trim_h_mm": 75.0,
        "bleed_mm": 6.0,       # 6mm wrap-around edge -> 87mm full bleed diameter
        "safe_mm": 3.0,        # 69mm safe face diameter
        "recommended_dpi": 300,
        "require_transparency": False,
        "notes": "75mm finished face; 87mm outer wrap bleed; keep logos/text inside 69mm safe circle.",
    },
    "standee_150mm": {
        "name": "150mm Acrylic Standee (150mm 壓克力立牌)",
        "shape": "standee",
        "trim_w_mm": 100.0,
        "trim_h_mm": 150.0,
        "bleed_mm": 5.0,       # 110x160mm canvas with contour + white-ink margin
        "safe_mm": 5.0,
        "tenon_w_mm": 18.0,
        "tenon_h_mm": 4.0,
        "recommended_dpi": 300,
        "require_transparency": True,
        "notes": "150mm tall die-cut acrylic standee; transparent background required; include CUTLINE and WHITE_INK layers; bottom 18x4mm tenon for 3mm acrylic base.",
    },
    "keychain_60mm": {
        "name": "60mm Acrylic Keychain (60mm 壓克力鑰匙圈 / 吊飾)",
        "shape": "keychain",
        "trim_w_mm": 60.0,
        "trim_h_mm": 60.0,
        "bleed_mm": 3.0,       # 66x66mm canvas
        "safe_mm": 4.0,
        "hole_d_mm": 3.5,
        "recommended_dpi": 300,
        "require_transparency": True,
        "notes": "60x60mm die-cut acrylic charm; transparent background + WHITE_INK + CUTLINE; top hanging lug with 3.5mm diameter keyring hole.",
    },
    "mousepad_900x400": {
        "name": "900x400mm Desk Mat / Mousepad (900x400mm 鎖邊桌墊 / 滑鼠墊)",
        "shape": "rounded_rect",
        "trim_w_mm": 900.0,
        "trim_h_mm": 400.0,
        "bleed_mm": 10.0,      # 920x420mm canvas for thermal sublimation + overlock stitching
        "safe_mm": 15.0,       # keep text/logos >= 15mm clear of stitched border
        "corner_r_mm": 12.0,
        "recommended_dpi": 300,
        "min_acceptable_dpi": 150,
        "require_transparency": False,
        "notes": "900x400mm stitched desk mat; 10mm bleed all sides (920x420mm); 15mm safe margin clear of overlock stitch; 300 DPI ideal (150 DPI minimum for large-format sublimation).",
    },
    "pit_pass_90x130": {
        "name": "90x130mm Racing Pit Pass (90x130mm 賽道證件卡 / 掛牌)",
        "shape": "pit_pass",
        "trim_w_mm": 90.0,
        "trim_h_mm": 130.0,
        "bleed_mm": 3.0,       # 96x136mm canvas
        "safe_mm": 5.0,
        "corner_r_mm": 4.0,
        "slot_w_mm": 15.0,
        "slot_h_mm": 4.0,
        "slot_top_offset_mm": 10.0,
        "recommended_dpi": 300,
        "require_transparency": False,
        "notes": "90x130mm PVC/laminated pit pass with R4mm rounded corners and 15x4mm centered lanyard punch slot 10mm from top trim edge.",
    },
    "sticker_sheet_a5": {
        "name": "A5 Kiss-Cut Sticker Sheet (A5 模切貼紙套組 148x210mm)",
        "shape": "sticker_sheet",
        "trim_w_mm": 148.0,
        "trim_h_mm": 210.0,
        "bleed_mm": 3.0,       # 154x216mm canvas
        "safe_mm": 6.0,
        "recommended_dpi": 300,
        "require_transparency": False,
        "notes": "A5 (148x210mm) vinyl sticker sheet with 3mm outer bleed and 2mm kiss-cut spacing between decals.",
    },
}


def mm_to_px(mm: float, dpi: int = 300) -> int:
    return int(round(mm * dpi / MM_PER_INCH))


def normalize_hex(hex_str: str) -> str:
    s = hex_str.strip().lstrip("#").upper()
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6 or not re.fullmatch(r"[0-9A-F]{6}", s):
        raise ValueError(f"Invalid hex color: {hex_str!r}")
    return f"#{s}"


def hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    h = normalize_hex(hex_str)[1:]
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return s or "color"


# ---------------------------------------------------------------------------
# Flexible Loaders for Inventory & Palettes
# ---------------------------------------------------------------------------

def _extract_inventory_items(data: Any) -> list[dict[str, Any]]:
    """Normalize diverse asset_inventory.json structures into a flat list of dicts."""
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("assets", "files", "items", "entries", "records", "images"):
            val = data.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
        # Nested by folder/category dict
        for key in ("folders", "categories", "by_folder", "by_category"):
            val = data.get(key)
            if isinstance(val, dict):
                out: list[dict[str, Any]] = []
                for cat, items in val.items():
                    if isinstance(items, list):
                        for item in items:
                            if isinstance(item, dict):
                                copy = dict(item)
                                copy.setdefault("category", cat)
                                out.append(copy)
                    elif isinstance(items, dict):
                        sub = items.get("files") or items.get("assets") or items.get("items") or []
                        if isinstance(sub, list):
                            for item in sub:
                                if isinstance(item, dict):
                                    copy = dict(item)
                                    copy.setdefault("category", cat)
                                    out.append(copy)
                if out:
                    return out
    return []


def _normalize_asset_record(raw: dict[str, Any]) -> dict[str, Any]:
    path_str = str(
        raw.get("absolute_path")
        or raw.get("full_path")
        or raw.get("abs_path")
        or raw.get("path")
        or raw.get("relative_path")
        or raw.get("rel_path")
        or raw.get("file")
        or raw.get("filename")
        or ""
    )
    rel_path = str(raw.get("relative_path") or raw.get("rel_path") or "")
    if not rel_path and path_str:
        try:
            rel_path = str(Path(path_str).relative_to(WORKSPACE_ROOT))
        except Exception:
            rel_path = path_str

    full_path = path_str
    if full_path and not Path(full_path).is_absolute():
        full_path = str(WORKSPACE_ROOT / full_path)

    # Dimensions
    width = raw.get("width") or raw.get("w") or 0
    height = raw.get("height") or raw.get("h") or 0
    if (not width or not height) and isinstance(raw.get("dimensions"), dict):
        width = raw["dimensions"].get("width") or raw["dimensions"].get("w") or 0
        height = raw["dimensions"].get("height") or raw["dimensions"].get("h") or 0
    if (not width or not height) and isinstance(raw.get("dimensions"), (list, tuple)) and len(raw["dimensions"]) >= 2:
        width, height = raw["dimensions"][0], raw["dimensions"][1]
    if (not width or not height):
        dim_str = str(raw.get("dimensions") or raw.get("resolution") or raw.get("size_px") or "")
        m = re.search(r"(\d+)\s*[xX×]\s*(\d+)", dim_str)
        if m:
            width, height = int(m.group(1)), int(m.group(2))
    width = int(width or 0)
    height = int(height or 0)

    # Category, Subcategory, Folder & Year
    folder = str(raw.get("folder") or raw.get("top_folder") or "")
    category = str(raw.get("category") or folder or "")
    subcategory = str(raw.get("subcategory") or "")
    asset_type = str(raw.get("asset_type") or "")
    if not category and rel_path:
        parts = Path(rel_path).parts
        if parts:
            category = parts[0]

    year = raw.get("year")
    if year is None:
        m_yr = re.search(r"(20[12]\d)", f"{rel_path} {raw.get('tags', '')}")
        year = int(m_yr.group(1)) if m_yr else None
    else:
        try:
            year = int(year)
        except Exception:
            pass

    tags = raw.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in re.split(r"[,;]+", tags) if t.strip()]

    q_flags = [str(f).lower() for f in (raw.get("quality_flags") or raw.get("flags") or [])]
    is_low_res = bool(
        raw.get("is_low_res")
        or raw.get("low_res")
        or ("low_res" in q_flags)
        or (width > 0 and height > 0 and min(width, height) < 400)
    )
    dup_of = raw.get("duplicate_of")
    is_duplicate = bool(
        raw.get("is_duplicate_hash")
        or raw.get("is_duplicate")
        or raw.get("duplicate")
        or (bool(dup_of) if isinstance(dup_of, (list, str)) else False)
        or ("duplicate" in q_flags)
    )

    return {
        "id": raw.get("id"),
        "filename": raw.get("filename") or raw.get("name") or (Path(full_path).name if full_path else ""),
        "relative_path": rel_path,
        "full_path": full_path,
        "folder": folder,
        "category": category,
        "subcategory": subcategory or None,
        "asset_type": asset_type or None,
        "year": year,
        "width": width,
        "height": height,
        "min_side_px": raw.get("min_dimension") or (min(width, height) if (width and height) else 0),
        "max_side_px": raw.get("max_dimension") or max(width, height),
        "size_bytes": raw.get("size_bytes") or raw.get("file_size") or raw.get("bytes") or 0,
        "extension": raw.get("extension") or raw.get("ext") or (Path(full_path).suffix.lower() if full_path else ""),
        "tags": tags,
        "quality_flags": raw.get("quality_flags") or [],
        "is_low_res": is_low_res,
        "is_duplicate": is_duplicate,
        "duplicate_of": dup_of,
        "sha256": raw.get("sha256") or raw.get("hash") or raw.get("md5"),
    }


def _normalize_swatch(item: Any, fallback_name: str) -> dict[str, Any] | None:
    if isinstance(item, str):
        try:
            hx = normalize_hex(item)
            return {"name": fallback_name, "hex": hx, "rgb": list(hex_to_rgb(hx)), "role": ""}
        except ValueError:
            return None
    if isinstance(item, dict):
        hx_raw = item.get("hex") or item.get("$value") or item.get("value") or item.get("color")
        if not hx_raw and isinstance(item.get("rgb"), (list, tuple)) and len(item["rgb"]) >= 3:
            r, g, b = (int(item["rgb"][0]), int(item["rgb"][1]), int(item["rgb"][2]))
            hx_raw = f"#{r:02X}{g:02X}{b:02X}"
        if not isinstance(hx_raw, str):
            return None
        try:
            hx = normalize_hex(hx_raw)
        except ValueError:
            return None
        r, g, b = hex_to_rgb(hx)
        return {
            "name": str(item.get("name") or item.get("label") or item.get("id") or fallback_name),
            "name_zh": str(item.get("name_zh") or ""),
            "hex": hx,
            "rgb": [r, g, b],
            "role": str(item.get("role") or item.get("usage_notes") or item.get("usage") or item.get("description") or item.get("$description") or ""),
            "ratio": item.get("ratio"),
        }
    return None


def _load_normalized_palettes(palettes_path: Path) -> tuple[dict[str, list[dict[str, Any]]], str]:
    """
    Load palettes from master_palettes.json (handling arbitrary clean schemas),
    or fall back to existing 01/02/05 color archive JSON files if master_palettes.json
    is not yet present.
    """
    palettes: dict[str, list[dict[str, Any]]] = {}

    if palettes_path.exists():
        data = json.loads(palettes_path.read_text(encoding="utf-8"))
        source = str(palettes_path)

        def collect_from_dict(d: dict[str, Any], prefix: str = "") -> None:
            for k, v in d.items():
                if k.startswith("$") or k in (
                    "metadata", "meta", "version", "schema_version", "generated_at",
                    "description", "source_files", "sources", "exports", "summary",
                    "name", "swatch_count", "total_colors_across_groups",
                ):
                    continue
                key_name = f"{prefix}/{k}" if prefix else str(k)
                if isinstance(v, list):
                    swatches: list[dict[str, Any]] = []
                    for idx, elem in enumerate(v):
                        sw = _normalize_swatch(elem, f"{k}_{idx + 1}")
                        if sw:
                            swatches.append(sw)
                        elif isinstance(elem, dict):
                            # List of palette objects (e.g. [{"key": "...", "title": "...", "colors": [...]}])
                            sub_name = str(elem.get("key") or elem.get("name") or elem.get("id") or elem.get("title") or elem.get("year") or f"{key_name}_{idx + 1}")
                            sub_list = (
                                elem.get("colors")
                                or elem.get("swatches")
                                or elem.get("palette")
                                or elem.get("signature_palette")
                                or elem.get("tokens")
                            )
                            if isinstance(sub_list, list):
                                sub_sw = [
                                    s for i, x in enumerate(sub_list)
                                    if (s := _normalize_swatch(x, f"{sub_name}_{i + 1}")) is not None
                                ]
                                if sub_sw:
                                    palettes[sub_name] = sub_sw
                            elif isinstance(sub_list, dict):
                                sub_sw = [
                                    s for sk, sv in sub_list.items()
                                    if (s := _normalize_swatch(sv, str(sk))) is not None
                                ]
                                if sub_sw:
                                    palettes[sub_name] = sub_sw
                    if swatches:
                        palettes[key_name] = swatches
                elif isinstance(v, dict):
                    # Check if v itself is a palette object containing colors/swatches
                    sub_list = v.get("colors") or v.get("swatches") or v.get("palette") or v.get("signature_palette")
                    if isinstance(sub_list, list):
                        swatches = [
                            s for i, x in enumerate(sub_list)
                            if (s := _normalize_swatch(x, f"{k}_{i + 1}")) is not None
                        ]
                        if swatches:
                            palettes[str(v.get("name") or key_name)] = swatches
                            continue
                    # Check if v is a dict of name -> hex / token dict
                    direct_sw = []
                    nested_dict = {}
                    for sk, sv in v.items():
                        sw = _normalize_swatch(sv, str(sk))
                        if sw:
                            direct_sw.append(sw)
                        elif isinstance(sv, (dict, list)):
                            nested_dict[sk] = sv
                    if direct_sw:
                        palettes[key_name] = direct_sw
                    if nested_dict:
                        collect_from_dict(nested_dict, prefix="" if k in ("palettes", "groups", "themes", "years") else key_name)

        if isinstance(data, dict):
            collect_from_dict(data)
        elif isinstance(data, list):
            collect_from_dict({"palettes": data})

        if palettes:
            return palettes, source

    # Fallback: read existing archive JSONs from 01 / 02 / 05 + RoboMaster core accents
    fallback_sources: list[str] = []
    for rel in (
        r"01_Video_16Years_ThemeColors\all_16years_theme_colors.json",
        r"02_Recent4Years_ColorArchive\recent_4years_palettes.json",
        r"05_2016_2018_2020_ColorArchive\2016_2018_2020_palettes.json",
    ):
        p = WORKSPACE_ROOT / rel
        if p.exists():
            fallback_sources.append(str(p))
            try:
                entries = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(entries, list):
                    for entry in entries:
                        if not isinstance(entry, dict):
                            continue
                        yr = entry.get("year")
                        pname = f"RacingMiku_{yr}" if yr else str(entry.get("name") or "Archive")
                        raw_list = entry.get("signature_palette") or entry.get("colors") or []
                        swatches = [
                            s for i, x in enumerate(raw_list)
                            if (s := _normalize_swatch(x, f"{pname}_{i + 1}")) is not None
                        ]
                        if swatches:
                            palettes[pname] = swatches
            except Exception:
                pass

    # Built-in RoboMaster x GSR core accents fallback
    palettes.setdefault(
        "RoboMaster_Core_Accents",
        [
            {"name": "RM_Red_Team", "hex": "#E60012", "rgb": [230, 0, 18], "role": "RoboMaster Red Faction LED"},
            {"name": "RM_Blue_Team", "hex": "#0088FF", "rgb": [0, 136, 255], "role": "RoboMaster Blue Faction LED"},
            {"name": "RM_Carbon_Black", "hex": "#12161B", "rgb": [18, 22, 27], "role": "Carbon Fiber Chassis Base"},
            {"name": "RM_Titanium_Grey", "hex": "#3A424D", "rgb": [58, 66, 77], "role": "CNC Aluminum Structural Grey"},
            {"name": "GSR_Miku_Teal", "hex": "#39C5BB", "rgb": [57, 197, 187], "role": "Signature Hatsune Miku Teal"},
            {"name": "GSR_Racing_Lime", "hex": "#A1E007", "rgb": [161, 224, 7], "role": "GSR Tactical Neon Lime"},
        ],
    )
    return palettes, "; ".join(fallback_sources) or "built-in-fallback"


# ---------------------------------------------------------------------------
# Palette Exporters (.aco v1+v2, .gpl, .css, W3C design_tokens.json)
# ---------------------------------------------------------------------------

def _write_aco(swatches: list[dict[str, Any]], output_path: Path) -> None:
    """Write a valid Adobe Photoshop binary swatch file (.aco) with both v1 and v2 blocks."""
    buf = bytearray()
    count = len(swatches)

    # Version 1 header: version=1, count=N
    buf.extend(struct.pack(">HH", 1, count))
    for sw in swatches:
        r, g, b = sw["rgb"]
        # Color space 0 = RGB; 16-bit values scaled by 257 (0..65535)
        buf.extend(struct.pack(">HHHHH", 0, r * 257, g * 257, b * 257, 0))

    # Version 2 header: version=2, count=N (includes UTF-16BE names)
    buf.extend(struct.pack(">HH", 2, count))
    for sw in swatches:
        r, g, b = sw["rgb"]
        name = sw["name"]
        name_utf16 = (name + "\x00").encode("utf-16-be")
        char_len = len(name) + 1  # number of UTF-16 code units including NUL
        buf.extend(struct.pack(">HHHHH", 0, r * 257, g * 257, b * 257, 0))
        buf.extend(struct.pack(">I", char_len))
        buf.extend(name_utf16)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(bytes(buf))


def _write_gpl(palette_title: str, swatches: list[dict[str, Any]], output_path: Path) -> None:
    lines = [
        "GIMP Palette",
        f"Name: {palette_title}",
        "Columns: 6",
        "# Generated by merch-tools-mcp (RoboMaster x GSR Merch Toolchain)",
        "#",
    ]
    for sw in swatches:
        r, g, b = sw["rgb"]
        lines.append(f"{r:3d} {g:3d} {b:3d}\t{sw['name']} ({sw['hex']})")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_css(palette_title: str, swatches: list[dict[str, Any]], output_path: Path) -> None:
    lines = [
        f"/* {palette_title} — Generated by merch-tools-mcp */",
        ":root {",
    ]
    used: dict[str, int] = {}
    for sw in swatches:
        base = slugify(sw["name"])
        idx = used.get(base, 0) + 1
        used[base] = idx
        var_name = base if idx == 1 else f"{base}-{idx}"
        comment = f" /* {sw['role']} */" if sw.get("role") else ""
        lines.append(f"  --merch-{var_name}: {sw['hex']};{comment}")
    lines.append("}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_w3c_tokens(grouped: dict[str, list[dict[str, Any]]], output_path: Path) -> None:
    doc: dict[str, Any] = {
        "$schema": "https://design-tokens.github.io/community-group/format/",
        "$description": "RoboMaster x GOODSMILE RACING Merchandise Design Tokens (W3C Format for Figma Tokens Studio / Variables)",
        "color": {},
    }
    for pname, swatches in grouped.items():
        group_key = slugify(pname)
        group_obj: dict[str, Any] = {"$type": "color"}
        used: dict[str, int] = {}
        for sw in swatches:
            tkey = slugify(sw["name"])
            cnt = used.get(tkey, 0) + 1
            used[tkey] = cnt
            if cnt > 1:
                tkey = f"{tkey}-{cnt}"
            token_entry: dict[str, Any] = {
                "$value": sw["hex"],
                "$type": "color",
            }
            if sw.get("role"):
                token_entry["$description"] = sw["role"]
            group_obj[tkey] = token_entry
        doc["color"][group_key] = group_obj
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Pure-Python PSD Header + ResolutionInfo (8BIM 0x03ED) Parser
# ---------------------------------------------------------------------------

PSD_COLOR_MODES = {
    0: "Bitmap",
    1: "Grayscale",
    2: "Indexed",
    3: "RGB",
    4: "CMYK",
    7: "Multichannel",
    8: "Duotone",
    9: "Lab",
}


def inspect_psd_header(file_path: Path) -> dict[str, Any]:
    """Parse Adobe PSD/PSB binary header & 8BIM ResolutionInfo block without external deps."""
    raw = file_path.read_bytes()
    if len(raw) < 26 or raw[:4] != b"8BPS":
        raise ValueError("Not a valid Adobe PSD/PSB file (missing 8BPS signature)")

    version, = struct.unpack(">H", raw[4:6])
    channels, height, width, depth, color_mode_id = struct.unpack(">HIIHH", raw[12:26])
    color_mode = PSD_COLOR_MODES.get(color_mode_id, f"Unknown({color_mode_id})")

    # Skip Color Mode Data Section
    pos = 26
    if pos + 4 > len(raw):
        return {"version": version, "width": width, "height": height, "channels": channels, "depth": depth, "color_mode": color_mode, "dpi": None}
    color_data_len, = struct.unpack(">I", raw[pos:pos + 4])
    pos += 4 + color_data_len

    # Read Image Resources Section to find 8BIM resource ID 0x03ED (1005 = ResolutionInfo)
    dpi_x: float | None = None
    dpi_y: float | None = None
    if pos + 4 <= len(raw):
        res_len, = struct.unpack(">I", raw[pos:pos + 4])
        pos += 4
        res_end = min(len(raw), pos + res_len)
        while pos + 12 <= res_end:
            sig = raw[pos:pos + 4]
            if sig not in (b"8BIM", b"MeSa"):
                break
            res_id, = struct.unpack(">H", raw[pos + 4:pos + 6])
            name_len = raw[pos + 6]
            # Pascal string padded to even length (including length byte)
            name_total = name_len + 1
            if name_total % 2 == 1:
                name_total += 1
            pos += 6 + name_total
            if pos + 4 > res_end:
                break
            data_size, = struct.unpack(">I", raw[pos:pos + 4])
            pos += 4
            data_start = pos
            data_end = pos + data_size
            if res_id == 0x03ED and data_size >= 16 and data_end <= len(raw):
                h_res_fixed, h_res_unit, _w_unit, v_res_fixed, v_res_unit, _h_unit = struct.unpack(
                    ">IHH IHH".replace(" ", ""), raw[data_start:data_start + 16]
                )
                h_val = h_res_fixed / 65536.0
                v_val = v_res_fixed / 65536.0
                # Unit 1 = pixels/inch, Unit 2 = pixels/cm
                dpi_x = h_val * 2.54 if h_res_unit == 2 else h_val
                dpi_y = v_val * 2.54 if v_res_unit == 2 else v_val
                break
            pos = data_end + (data_size % 2)

    return {
        "version": "PSB" if version == 2 else "PSD",
        "width": width,
        "height": height,
        "channels": channels,
        "bit_depth": depth,
        "color_mode": color_mode,
        "has_alpha_channel": (color_mode == "RGB" and channels >= 4) or (color_mode == "CMYK" and channels >= 5) or (color_mode == "Grayscale" and channels >= 2),
        "dpi": [round(dpi_x, 2), round(dpi_y, 2)] if (dpi_x and dpi_y) else None,
    }


# ---------------------------------------------------------------------------
# SVG Dieline Generator
# ---------------------------------------------------------------------------

def _crop_marks_svg(x: float, y: float, w: float, h: float, bleed: float) -> str:
    """Return corner registration/crop marks aligned to the trim rectangle."""
    m = max(1.5, min(bleed * 0.7, 4.0))
    gap = 0.6
    lines = [
        # Top-left
        (x - bleed, y, x - gap, y),
        (x, y - bleed, x, y - gap),
        # Top-right
        (x + w + gap, y, x + w + bleed, y),
        (x + w, y - bleed, x + w, y - gap),
        # Bottom-left
        (x - bleed, y + h, x - gap, y + h),
        (x, y + h + gap, x, y + h + bleed),
        # Bottom-right
        (x + w + gap, y + h, x + w + bleed, y + h),
        (x + w, y + h + gap, x + w, y + h + bleed),
    ]
    return "\n".join(
        f'    <line x1="{x1:.3f}" y1="{y1:.3f}" x2="{x2:.3f}" y2="{y2:.3f}" stroke="#222222" stroke-width="0.2" />'
        for x1, y1, x2, y2 in lines
    )


def build_dieline_svg_content(
    preset_key: str,
    custom_width_mm: float = 0.0,
    custom_height_mm: float = 0.0,
    custom_bleed_mm: float = 3.0,
    custom_safe_mm: float = 3.0,
    title: str = "",
) -> tuple[str, dict[str, Any]]:
    if preset_key == "custom":
        if custom_width_mm <= 0 or custom_height_mm <= 0:
            raise ValueError("For preset='custom', custom_width_mm and custom_height_mm must be > 0.")
        spec = {
            "name": title or f"Custom Dieline ({custom_width_mm}x{custom_height_mm}mm)",
            "shape": "rect",
            "trim_w_mm": float(custom_width_mm),
            "trim_h_mm": float(custom_height_mm),
            "bleed_mm": float(max(0.0, custom_bleed_mm)),
            "safe_mm": float(max(0.0, custom_safe_mm)),
            "recommended_dpi": 300,
            "notes": "Custom rectangular print dieline.",
        }
    else:
        if preset_key not in MERCH_PRESETS:
            raise ValueError(f"Unknown preset {preset_key!r}. Available: {', '.join(MERCH_PRESETS.keys())}, custom")
        spec = dict(MERCH_PRESETS[preset_key])
        if title:
            spec["name"] = title

    trim_w = float(spec["trim_w_mm"])
    trim_h = float(spec["trim_h_mm"])
    bleed = float(spec["bleed_mm"])
    safe = float(spec["safe_mm"])
    dpi = int(spec.get("recommended_dpi", 300))
    shape = spec["shape"]

    canvas_w = trim_w + 2.0 * bleed
    canvas_h = trim_h + 2.0 * bleed
    cx = canvas_w / 2.0
    cy = canvas_h / 2.0
    px_w = mm_to_px(canvas_w, dpi)
    px_h = mm_to_px(canvas_h, dpi)

    bleed_elems: list[str] = []
    trim_elems: list[str] = []
    safe_elems: list[str] = []
    special_elems: list[str] = []
    white_ink_elems: list[str] = []

    if shape == "circle":
        r_bleed = canvas_w / 2.0
        r_trim = trim_w / 2.0
        r_safe = max(1.0, r_trim - safe)
        bleed_elems.append(
            f'    <circle cx="{cx:.3f}" cy="{cy:.3f}" r="{r_bleed - 0.15:.3f}" fill="none" stroke="#FF00FF" stroke-width="0.3" stroke-dasharray="2.5,1.5" />'
        )
        trim_elems.append(
            f'    <circle cx="{cx:.3f}" cy="{cy:.3f}" r="{r_trim:.3f}" fill="none" stroke="#E60012" stroke-width="0.35" />'
        )
        safe_elems.append(
            f'    <circle cx="{cx:.3f}" cy="{cy:.3f}" r="{r_safe:.3f}" fill="none" stroke="#00B050" stroke-width="0.3" stroke-dasharray="1.8,1.2" />'
        )
        # Center crosshair
        special_elems.append(
            f'    <line x1="{cx - 3:.3f}" y1="{cy:.3f}" x2="{cx + 3:.3f}" y2="{cy:.3f}" stroke="#00AEEF" stroke-width="0.2" />'
        )
        special_elems.append(
            f'    <line x1="{cx:.3f}" y1="{cy - 3:.3f}" x2="{cx:.3f}" y2="{cy + 3:.3f}" stroke="#00AEEF" stroke-width="0.2" />'
        )

    elif shape == "standee":
        tenon_w = float(spec.get("tenon_w_mm", 18.0))
        tenon_h = float(spec.get("tenon_h_mm", 4.0))
        body_h = trim_h - tenon_h
        tx = bleed
        ty = bleed
        r_corner = 8.0
        # Bleed box
        bleed_elems.append(
            f'    <rect x="0.15" y="0.15" width="{canvas_w - 0.3:.3f}" height="{canvas_h - 0.3:.3f}" rx="10" ry="10" fill="none" stroke="#FF00FF" stroke-width="0.3" stroke-dasharray="2.5,1.5" />'
        )
        # Acrylic die-cut silhouette path with bottom tenon tab
        tenon_x0 = cx - tenon_w / 2.0
        tenon_x1 = cx + tenon_w / 2.0
        bottom_y = ty + body_h
        d_cut = (
            f"M {tx + r_corner:.3f} {ty:.3f} "
            f"L {tx + trim_w - r_corner:.3f} {ty:.3f} "
            f"Q {tx + trim_w:.3f} {ty:.3f} {tx + trim_w:.3f} {ty + r_corner:.3f} "
            f"L {tx + trim_w:.3f} {bottom_y - r_corner:.3f} "
            f"Q {tx + trim_w:.3f} {bottom_y:.3f} {tx + trim_w - r_corner:.3f} {bottom_y:.3f} "
            f"L {tenon_x1:.3f} {bottom_y:.3f} "
            f"L {tenon_x1:.3f} {ty + trim_h:.3f} "
            f"L {tenon_x0:.3f} {ty + trim_h:.3f} "
            f"L {tenon_x0:.3f} {bottom_y:.3f} "
            f"L {tx + r_corner:.3f} {bottom_y:.3f} "
            f"Q {tx:.3f} {bottom_y:.3f} {tx:.3f} {bottom_y - r_corner:.3f} "
            f"L {tx:.3f} {ty + r_corner:.3f} "
            f"Q {tx:.3f} {ty:.3f} {tx + r_corner:.3f} {ty:.3f} Z"
        )
        trim_elems.append(
            f'    <path d="{d_cut}" fill="none" stroke="#E60012" stroke-width="0.35" />'
        )
        # White ink inset guide (2mm inside cutline, excluding tenon)
        wi_inset = 2.0
        white_ink_elems.append(
            f'    <rect x="{tx + wi_inset:.3f}" y="{ty + wi_inset:.3f}" width="{trim_w - 2 * wi_inset:.3f}" height="{body_h - 2 * wi_inset:.3f}" rx="6" ry="6" fill="rgba(0,174,239,0.06)" stroke="#00AEEF" stroke-width="0.3" stroke-dasharray="3,1.5" />'
        )
        # Safe art area
        safe_elems.append(
            f'    <rect x="{tx + safe:.3f}" y="{ty + safe:.3f}" width="{trim_w - 2 * safe:.3f}" height="{body_h - 2 * safe:.3f}" rx="4" ry="4" fill="none" stroke="#00B050" stroke-width="0.3" stroke-dasharray="1.8,1.2" />'
        )
        # Tenon highlight + base slot note
        special_elems.append(
            f'    <rect x="{tenon_x0:.3f}" y="{bottom_y:.3f}" width="{tenon_w:.3f}" height="{tenon_h:.3f}" fill="rgba(255,165,0,0.12)" stroke="#FF8800" stroke-width="0.25" />'
        )
        special_elems.append(
            f'    <text x="{cx:.3f}" y="{bottom_y + tenon_h - 1.0:.3f}" font-family="Arial, sans-serif" font-size="2.2" fill="#CC6600" text-anchor="middle">TENON {tenon_w:.0f}x{tenon_h:.0f}mm (3mm slot)</text>'
        )

    elif shape == "keychain":
        hole_d = float(spec.get("hole_d_mm", 3.5))
        hole_r = hole_d / 2.0
        lug_r = hole_r + 2.5
        tx = bleed
        ty = bleed + 5.0  # leave room at top for hanging lug inside trim_h
        charm_h = trim_h - 5.0
        lug_cy = bleed + lug_r
        bleed_elems.append(
            f'    <rect x="0.15" y="0.15" width="{canvas_w - 0.3:.3f}" height="{canvas_h - 0.3:.3f}" rx="6" ry="6" fill="none" stroke="#FF00FF" stroke-width="0.3" stroke-dasharray="2.5,1.5" />'
        )
        # Outer die-cut body + top lug ring
        trim_elems.append(
            f'    <rect x="{tx:.3f}" y="{ty:.3f}" width="{trim_w:.3f}" height="{charm_h:.3f}" rx="8" ry="8" fill="none" stroke="#E60012" stroke-width="0.35" />'
        )
        trim_elems.append(
            f'    <circle cx="{cx:.3f}" cy="{lug_cy:.3f}" r="{lug_r:.3f}" fill="none" stroke="#E60012" stroke-width="0.35" />'
        )
        # Punch hole
        special_elems.append(
            f'    <circle cx="{cx:.3f}" cy="{lug_cy:.3f}" r="{hole_r:.3f}" fill="rgba(230,0,18,0.1)" stroke="#E60012" stroke-width="0.3" />'
        )
        # White ink inset
        white_ink_elems.append(
            f'    <rect x="{tx + 2:.3f}" y="{ty + 2:.3f}" width="{trim_w - 4:.3f}" height="{charm_h - 4:.3f}" rx="6" ry="6" fill="rgba(0,174,239,0.06)" stroke="#00AEEF" stroke-width="0.25" stroke-dasharray="2.5,1.2" />'
        )
        # Safe area
        safe_elems.append(
            f'    <rect x="{tx + safe:.3f}" y="{ty + safe:.3f}" width="{trim_w - 2 * safe:.3f}" height="{charm_h - 2 * safe:.3f}" rx="4" ry="4" fill="none" stroke="#00B050" stroke-width="0.3" stroke-dasharray="1.8,1.2" />'
        )

    elif shape == "pit_pass":
        r_c = float(spec.get("corner_r_mm", 4.0))
        slot_w = float(spec.get("slot_w_mm", 15.0))
        slot_h = float(spec.get("slot_h_mm", 4.0))
        slot_offset = float(spec.get("slot_top_offset_mm", 10.0))
        bleed_elems.append(
            f'    <rect x="0.15" y="0.15" width="{canvas_w - 0.3:.3f}" height="{canvas_h - 0.3:.3f}" fill="none" stroke="#FF00FF" stroke-width="0.3" stroke-dasharray="2.5,1.5" />'
        )
        trim_elems.append(
            f'    <rect x="{bleed:.3f}" y="{bleed:.3f}" width="{trim_w:.3f}" height="{trim_h:.3f}" rx="{r_c:.3f}" ry="{r_c:.3f}" fill="none" stroke="#E60012" stroke-width="0.35" />'
        )
        safe_elems.append(
            f'    <rect x="{bleed + safe:.3f}" y="{bleed + safe:.3f}" width="{trim_w - 2 * safe:.3f}" height="{trim_h - 2 * safe:.3f}" rx="2" ry="2" fill="none" stroke="#00B050" stroke-width="0.3" stroke-dasharray="1.8,1.2" />'
        )
        # Lanyard punch slot + keep-clear zone around slot
        slot_x = cx - slot_w / 2.0
        slot_y = bleed + slot_offset - slot_h / 2.0
        special_elems.append(
            f'    <rect x="{slot_x:.3f}" y="{slot_y:.3f}" width="{slot_w:.3f}" height="{slot_h:.3f}" rx="{slot_h / 2.0:.3f}" ry="{slot_h / 2.0:.3f}" fill="rgba(230,0,18,0.12)" stroke="#E60012" stroke-width="0.3" />'
        )
        special_elems.append(
            f'    <rect x="{slot_x - 3:.3f}" y="{slot_y - 3:.3f}" width="{slot_w + 6:.3f}" height="{slot_h + 6:.3f}" rx="3" ry="3" fill="none" stroke="#FF8800" stroke-width="0.25" stroke-dasharray="1.5,1" />'
        )
        special_elems.append(_crop_marks_svg(bleed, bleed, trim_w, trim_h, bleed))

    elif shape == "sticker_sheet":
        bleed_elems.append(
            f'    <rect x="0.15" y="0.15" width="{canvas_w - 0.3:.3f}" height="{canvas_h - 0.3:.3f}" fill="none" stroke="#FF00FF" stroke-width="0.3" stroke-dasharray="2.5,1.5" />'
        )
        trim_elems.append(
            f'    <rect x="{bleed:.3f}" y="{bleed:.3f}" width="{trim_w:.3f}" height="{trim_h:.3f}" fill="none" stroke="#E60012" stroke-width="0.35" />'
        )
        safe_elems.append(
            f'    <rect x="{bleed + safe:.3f}" y="{bleed + safe:.3f}" width="{trim_w - 2 * safe:.3f}" height="{trim_h - 2 * safe:.3f}" fill="none" stroke="#00B050" stroke-width="0.3" stroke-dasharray="1.8,1.2" />'
        )
        # Kiss-cut decal zones inside safe area (sx..sx+136, sy..sy+198)
        sx = bleed + safe
        sy = bleed + safe
        # Row 1: Top racing header stripe (132 x 26mm)
        special_elems.append(
            f'    <rect x="{sx + 2:.3f}" y="{sy + 2:.3f}" width="132.000" height="26.000" rx="4" ry="4" fill="rgba(0,174,239,0.06)" stroke="#00AEEF" stroke-width="0.35" />'
        )
        # Row 2: Two 56mm hero character die-cut frames
        special_elems.append(
            f'    <rect x="{sx + 2:.3f}" y="{sy + 34:.3f}" width="63.000" height="68.000" rx="8" ry="8" fill="rgba(0,174,239,0.06)" stroke="#00AEEF" stroke-width="0.35" />'
        )
        special_elems.append(
            f'    <rect x="{sx + 71:.3f}" y="{sy + 34:.3f}" width="63.000" height="68.000" rx="8" ry="8" fill="rgba(0,174,239,0.06)" stroke="#00AEEF" stroke-width="0.35" />'
        )
        # Row 3: Three Ø40mm round emblem kiss-cut stickers
        for i, rx_off in enumerate((23.0, 68.0, 113.0)):
            special_elems.append(
                f'    <circle cx="{sx + rx_off:.3f}" cy="{sy + 128:.3f}" r="20.000" fill="rgba(0,174,239,0.06)" stroke="#00AEEF" stroke-width="0.35" />'
            )
        # Row 4: Two armor/chassis racing number & tech strips (63 x 38mm)
        special_elems.append(
            f'    <rect x="{sx + 2:.3f}" y="{sy + 154:.3f}" width="63.000" height="38.000" rx="4" ry="4" fill="rgba(0,174,239,0.06)" stroke="#00AEEF" stroke-width="0.35" />'
        )
        special_elems.append(
            f'    <rect x="{sx + 71:.3f}" y="{sy + 154:.3f}" width="63.000" height="38.000" rx="4" ry="4" fill="rgba(0,174,239,0.06)" stroke="#00AEEF" stroke-width="0.35" />'
        )
        special_elems.append(_crop_marks_svg(bleed, bleed, trim_w, trim_h, bleed))

    else:
        # rect or rounded_rect (e.g. mousepad_900x400, custom)
        r_c = float(spec.get("corner_r_mm", 0.0))
        stroke_scale = max(0.35, min(canvas_w / 300.0, 1.5))
        bleed_elems.append(
            f'    <rect x="{stroke_scale / 2:.3f}" y="{stroke_scale / 2:.3f}" width="{canvas_w - stroke_scale:.3f}" height="{canvas_h - stroke_scale:.3f}" rx="{r_c + bleed * 0.4:.3f}" ry="{r_c + bleed * 0.4:.3f}" fill="none" stroke="#FF00FF" stroke-width="{stroke_scale:.2f}" stroke-dasharray="{stroke_scale * 6:.1f},{stroke_scale * 3:.1f}" />'
        )
        trim_elems.append(
            f'    <rect x="{bleed:.3f}" y="{bleed:.3f}" width="{trim_w:.3f}" height="{trim_h:.3f}" rx="{r_c:.3f}" ry="{r_c:.3f}" fill="none" stroke="#E60012" stroke-width="{stroke_scale * 1.15:.2f}" />'
        )
        safe_elems.append(
            f'    <rect x="{bleed + safe:.3f}" y="{bleed + safe:.3f}" width="{trim_w - 2 * safe:.3f}" height="{trim_h - 2 * safe:.3f}" rx="{max(0.0, r_c - 3):.3f}" ry="{max(0.0, r_c - 3):.3f}" fill="none" stroke="#00B050" stroke-width="{stroke_scale:.2f}" stroke-dasharray="{stroke_scale * 4:.1f},{stroke_scale * 2.5:.1f}" />'
        )
        special_elems.append(_crop_marks_svg(bleed, bleed, trim_w, trim_h, bleed))

    # Annotation font size scaled cleanly to canvas size
    font_sz = max(2.0, min(canvas_w, canvas_h) * 0.028)
    label_y = min(canvas_h - bleed - safe * 0.35, cy + font_sz * 1.6)
    if shape == "circle":
        label_y = cy + (trim_w * 0.22)

    spec_line_1 = f"{spec['name']}"
    spec_line_2 = f"Trim: {trim_w:g}x{trim_h:g}mm | Bleed: +{bleed:g}mm ({canvas_w:g}x{canvas_h:g}mm) | Safe: -{safe:g}mm"
    spec_line_3 = f"{dpi} DPI Canvas: {px_w} x {px_h} px | Magenta=Bleed, Red=Trim/Cut, Green=Safe"

    svg = f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg"
     width="{canvas_w:g}mm"
     height="{canvas_h:g}mm"
     viewBox="0 0 {canvas_w:.3f} {canvas_h:.3f}"
     data-preset="{xml_escape(preset_key)}"
     data-trim-mm="{trim_w:g}x{trim_h:g}"
     data-bleed-mm="{bleed:g}"
     data-safe-mm="{safe:g}"
     data-canvas-mm="{canvas_w:g}x{canvas_h:g}"
     data-dpi="{dpi}"
     data-canvas-px="{px_w}x{px_h}">
  <title>{xml_escape(spec['name'])}</title>
  <desc>{xml_escape(spec.get('notes', ''))}</desc>

  <!-- NON-PRINTING GUIDE LAYERS: Hide before final factory export (keep CUTLINE & WHITE_INK for acrylic) -->
  <g id="BLEED_AREA" inkscape:label="BLEED_AREA" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape">
{chr(10).join(bleed_elems)}
  </g>

  <g id="TRIM_LINE" inkscape:label="TRIM_LINE" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape">
{chr(10).join(trim_elems)}
  </g>

  <g id="SAFE_AREA" inkscape:label="SAFE_AREA" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape">
{chr(10).join(safe_elems)}
  </g>
"""
    if white_ink_elems:
        svg += f"""
  <g id="WHITE_INK_GUIDE" inkscape:label="WHITE_INK_GUIDE" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape">
{chr(10).join(white_ink_elems)}
  </g>
"""
    if special_elems:
        svg += f"""
  <g id="SPECIAL_FEATURES" inkscape:label="SPECIAL_FEATURES" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape">
{chr(10).join(special_elems)}
  </g>
"""

    svg += f"""
  <g id="DIMENSIONS_AND_SPECS" inkscape:label="DIMENSIONS_AND_SPECS" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" opacity="0.85">
    <text x="{cx:.3f}" y="{label_y - font_sz * 1.4:.3f}" font-family="Arial, Microsoft YaHei, sans-serif" font-size="{font_sz:.2f}" font-weight="bold" fill="#222222" text-anchor="middle">{xml_escape(spec_line_1)}</text>
    <text x="{cx:.3f}" y="{label_y:.3f}" font-family="Arial, sans-serif" font-size="{font_sz * 0.78:.2f}" fill="#444444" text-anchor="middle">{xml_escape(spec_line_2)}</text>
    <text x="{cx:.3f}" y="{label_y + font_sz * 1.15:.3f}" font-family="Arial, sans-serif" font-size="{font_sz * 0.72:.2f}" fill="#666666" text-anchor="middle">{xml_escape(spec_line_3)}</text>
  </g>
</svg>
"""
    # Verify XML well-formedness
    ET.fromstring(svg)

    meta = {
        "preset": preset_key,
        "name": spec["name"],
        "trim_mm": [trim_w, trim_h],
        "bleed_mm": bleed,
        "safe_mm": safe,
        "canvas_mm": [canvas_w, canvas_h],
        "recommended_dpi": dpi,
        "canvas_px_at_recommended_dpi": [px_w, px_h],
        "layers": [
            layer for layer, has in (
                ("BLEED_AREA", bool(bleed_elems)),
                ("TRIM_LINE", bool(trim_elems)),
                ("SAFE_AREA", bool(safe_elems)),
                ("WHITE_INK_GUIDE", bool(white_ink_elems)),
                ("SPECIAL_FEATURES", bool(special_elems)),
                ("DIMENSIONS_AND_SPECS", True),
            ) if has
        ],
    }
    return svg, meta


# ---------------------------------------------------------------------------
# Moodboard Font Helper
# ---------------------------------------------------------------------------

def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


# ---------------------------------------------------------------------------
# FastMCP Server Definition
# ---------------------------------------------------------------------------

mcp = FastMCP("merch-tools")


@mcp.tool()
def merch_search_assets(
    category: str = "",
    year: str = "",
    min_resolution: int = 0,
    keyword: str = "",
    exclude_low_res: bool = False,
    exclude_duplicates: bool = False,
    limit: int = 50,
    inventory_path: str = str(DEFAULT_INVENTORY_PATH),
) -> dict[str, Any]:
    """
    Search <MERCH_PREP_DIR>/asset_inventory.json (defaults to MERCH_WORKSPACE_ROOT/07_Merch_Design_Prep/asset_inventory.json)
    by category/folder, year, minimum resolution (min(width, height) >= min_resolution),
    and keyword (matches filename, path, category, or tags).
    """
    inv_path = Path(inventory_path)
    if not inv_path.exists():
        return {
            "ok": False,
            "error": f"Asset inventory not found at {inv_path}",
            "hint": "Ensure 07_Merch_Design_Prep\\asset_inventory.json has been generated.",
        }

    try:
        raw_data = json.loads(inv_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "error": f"Failed to parse {inv_path}: {exc}"}

    raw_items = _extract_inventory_items(raw_data)
    normalized = [_normalize_asset_record(item) for item in raw_items]

    cat_q = category.strip().lower()
    yr_q = str(year).strip()
    kw_q = keyword.strip().lower()

    matches: list[dict[str, Any]] = []
    for rec in normalized:
        if cat_q:
            cat_hay = f"{rec['category']} {rec.get('subcategory') or ''} {rec.get('folder') or ''} {rec['relative_path']}".lower()
            if cat_q not in cat_hay:
                continue
        if yr_q and str(rec.get("year") or "") != yr_q and yr_q not in rec["relative_path"]:
            continue
        if min_resolution > 0 and rec["min_side_px"] < min_resolution:
            continue
        if exclude_low_res and rec["is_low_res"]:
            continue
        if exclude_duplicates and rec["is_duplicate"]:
            continue
        if kw_q:
            haystack = " ".join([
                rec["filename"],
                rec["relative_path"],
                rec["category"],
                str(rec.get("subcategory") or ""),
                str(rec.get("folder") or ""),
                str(rec.get("asset_type") or ""),
                " ".join(str(t) for t in rec["tags"]),
            ]).lower()
            if kw_q not in haystack:
                continue
        matches.append(rec)

    # Sort highest resolution first for merch usability
    matches.sort(key=lambda r: (r["width"] * r["height"], r["filename"]), reverse=True)
    total_matches = len(matches)
    capped = matches[: max(1, min(limit, 500))]

    categories_available = sorted({r["category"] for r in normalized if r["category"]})
    years_available = sorted({str(r["year"]) for r in normalized if r.get("year")})

    return {
        "ok": True,
        "inventory_path": str(inv_path),
        "total_indexed": len(normalized),
        "total_matches": total_matches,
        "returned": len(capped),
        "filters": {
            "category": category,
            "year": year,
            "min_resolution": min_resolution,
            "keyword": keyword,
            "exclude_low_res": exclude_low_res,
            "exclude_duplicates": exclude_duplicates,
        },
        "available_categories": categories_available,
        "available_years": years_available,
        "results": capped,
    }


@mcp.tool()
def merch_list_palettes(
    palettes_path: str = str(DEFAULT_PALETTES_PATH),
    include_swatches: bool = True,
) -> dict[str, Any]:
    """
    List all consolidated RoboMaster x GSR master palettes from
    07_Merch_Design_Prep\\master_palettes.json (with automatic fallback to 01/02/05 archives).
    """
    p_path = Path(palettes_path)
    palettes, source = _load_normalized_palettes(p_path)
    summary = []
    total_swatches = 0
    for name, swatches in palettes.items():
        total_swatches += len(swatches)
        entry: dict[str, Any] = {
            "name": name,
            "swatch_count": len(swatches),
            "preview_hexes": [s["hex"] for s in swatches[:8]],
        }
        if include_swatches:
            entry["swatches"] = swatches
        summary.append(entry)

    return {
        "ok": True,
        "source": source,
        "palette_count": len(summary),
        "total_swatches": total_swatches,
        "palettes": summary,
    }


@mcp.tool()
def merch_export_palette(
    palette_name: str = "all",
    format: str = "aco",
    output_path: str = "",
    palettes_path: str = str(DEFAULT_PALETTES_PATH),
) -> dict[str, Any]:
    """
    Export one or all RoboMaster x GSR master palettes to:
      - 'aco': Adobe Photoshop binary swatch file (v1 + v2 with UTF-16BE swatch names)
      - 'gpl': GIMP / CLIP STUDIO PAINT palette file
      - 'css': CSS custom properties stylesheet
      - 'w3c' / 'design_tokens' / 'json': Figma W3C Design Tokens JSON
    """
    fmt = format.strip().lower().lstrip(".")
    if fmt in ("design_tokens", "tokens", "json", "figma"):
        fmt = "w3c"
    if fmt not in ("aco", "gpl", "css", "w3c"):
        return {"ok": False, "error": f"Unsupported format {format!r}. Use 'aco', 'gpl', 'css', or 'w3c'."}

    palettes, source = _load_normalized_palettes(Path(palettes_path))
    if not palettes:
        return {"ok": False, "error": f"No palettes found from {source}"}

    req = palette_name.strip()
    selected: dict[str, list[dict[str, Any]]] = {}
    if req.lower() == "master" and "master_swatches" in palettes:
        selected["master_swatches"] = palettes["master_swatches"]
        title = "RoboMaster x GSR Master Swatches"
    elif req.lower() in ("", "all", "master"):
        # Avoid duplicating master_swatches on top of the 6 groups when exporting "all"
        selected = {k: v for k, v in palettes.items() if k != "master_swatches"} or palettes
        title = "RoboMaster x GSR Master Palette"
    else:
        for k, v in palettes.items():
            if k.lower() == req.lower():
                selected[k] = v
                break
        if not selected:
            for k, v in palettes.items():
                if req.lower() in k.lower():
                    selected[k] = v
        if not selected:
            return {
                "ok": False,
                "error": f"Palette {palette_name!r} not found.",
                "available_palettes": list(palettes.keys()),
            }
        title = f"RoboMaster x GSR — {', '.join(selected.keys())}"

    flat_swatches: list[dict[str, Any]] = []
    for pname, sw_list in selected.items():
        for sw in sw_list:
            item = dict(sw)
            if len(selected) > 1 and not item["name"].startswith(pname):
                item["name"] = f"{pname}_{item['name']}"
            flat_swatches.append(item)

    ext = "json" if fmt == "w3c" else fmt
    if not output_path:
        safe_name = slugify(palette_name or "master")
        out_path = TOOLS_DIR / "exports" / f"palette_{safe_name}.{ext}"
    else:
        out_path = Path(output_path)

    if fmt == "aco":
        _write_aco(flat_swatches, out_path)
    elif fmt == "gpl":
        _write_gpl(title, flat_swatches, out_path)
    elif fmt == "css":
        _write_css(title, flat_swatches, out_path)
    elif fmt == "w3c":
        _write_w3c_tokens(selected, out_path)

    return {
        "ok": True,
        "source": source,
        "format": fmt,
        "palettes_exported": list(selected.keys()),
        "swatch_count": len(flat_swatches),
        "output_path": str(out_path),
        "size_bytes": out_path.stat().st_size,
    }


@mcp.tool()
def merch_generate_dieline_svg(
    preset: str = "badge_58mm",
    output_path: str = "",
    custom_width_mm: float = 0.0,
    custom_height_mm: float = 0.0,
    custom_bleed_mm: float = 3.0,
    custom_safe_mm: float = 3.0,
    title: str = "",
) -> dict[str, Any]:
    """
    Generate a precision mm-accurate vector SVG dieline with BLEED_AREA, TRIM_LINE,
    SAFE_AREA, WHITE_INK_GUIDE, SPECIAL_FEATURES, and DIMENSIONS_AND_SPECS layers.

    Presets: badge_58mm, badge_75mm, standee_150mm, keychain_60mm,
             mousepad_900x400, pit_pass_90x130, sticker_sheet_a5, custom.
    """
    try:
        svg_text, meta = build_dieline_svg_content(
            preset_key=preset.strip().lower(),
            custom_width_mm=custom_width_mm,
            custom_height_mm=custom_height_mm,
            custom_bleed_mm=custom_bleed_mm,
            custom_safe_mm=custom_safe_mm,
            title=title,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc), "available_presets": list(MERCH_PRESETS.keys()) + ["custom"]}

    if output_path:
        out_path = Path(output_path)
    else:
        fname = f"dieline_{preset.strip().lower()}.svg"
        out_path = DEFAULT_DIELINES_DIR / fname

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(svg_text, encoding="utf-8")

    return {
        "ok": True,
        "output_path": str(out_path),
        "size_bytes": out_path.stat().st_size,
        "xml_valid": True,
        **meta,
    }


@mcp.tool()
def merch_preflight_check(
    file_path: str,
    preset: str = "",
    target_width_mm: float = 0.0,
    target_height_mm: float = 0.0,
    bleed_mm: float = 0.0,
    min_dpi: int = 300,
    require_transparency: bool = False,
) -> dict[str, Any]:
    """
    Validate PNG/JPG/TIFF/PSD print readiness for merch production:
    pixel dimensions vs target mm (or preset), embedded & effective DPI >= min_dpi,
    bleed coverage, alpha/transparency check, color mode, and color statistics.
    """
    p = Path(file_path)
    if not p.exists():
        return {"ok": False, "status": "FAIL", "error": f"File not found: {p}"}

    ext = p.suffix.lower()
    checks: list[dict[str, Any]] = []
    spec = None
    if preset:
        pkey = preset.strip().lower()
        if pkey not in MERCH_PRESETS:
            return {"ok": False, "error": f"Unknown preset {preset!r}. Available: {', '.join(MERCH_PRESETS.keys())}"}
        spec = MERCH_PRESETS[pkey]
        if target_width_mm <= 0:
            target_width_mm = float(spec["trim_w_mm"]) + 2.0 * float(spec["bleed_mm"])
        if target_height_mm <= 0:
            target_height_mm = float(spec["trim_h_mm"]) + 2.0 * float(spec["bleed_mm"])
        if bleed_mm <= 0:
            bleed_mm = float(spec["bleed_mm"])
        if not require_transparency:
            require_transparency = bool(spec.get("require_transparency", False))
        if min_dpi == 300 and "min_acceptable_dpi" in spec:
            min_dpi = int(spec["min_acceptable_dpi"])

    # Extract dimensions, DPI, mode, and optional pixel array
    width = 0
    height = 0
    dpi_x: float | None = None
    dpi_y: float | None = None
    color_mode = "UNKNOWN"
    has_alpha = False
    has_transparent_pixels: bool | None = None
    color_stats: dict[str, Any] = {}
    bleed_edge_stats: dict[str, Any] = {}
    psd_meta: dict[str, Any] | None = None

    if ext in (".psd", ".psb"):
        try:
            psd_meta = inspect_psd_header(p)
            width = psd_meta["width"]
            height = psd_meta["height"]
            color_mode = psd_meta["color_mode"]
            has_alpha = bool(psd_meta["has_alpha_channel"])
            if psd_meta["dpi"]:
                dpi_x, dpi_y = psd_meta["dpi"][0], psd_meta["dpi"][1]
        except Exception as exc:
            return {"ok": False, "status": "FAIL", "error": f"Failed to parse PSD header: {exc}"}

    # Try PIL for pixel-level inspection (works for PNG/JPG/TIFF and composite PSDs)
    pil_ok = False
    try:
        with Image.open(p) as img:
            pil_ok = True
            if not width or not height:
                width, height = img.size
            if color_mode == "UNKNOWN":
                color_mode = img.mode
            if dpi_x is None:
                dpi_info = img.info.get("dpi")
                if isinstance(dpi_info, (tuple, list)) and len(dpi_info) >= 2 and dpi_info[0] and dpi_info[1]:
                    dpi_x, dpi_y = float(dpi_info[0]), float(dpi_info[1])
                elif img.info.get("jfif_density"):
                    jd = img.info["jfif_density"]
                    unit = img.info.get("jfif_unit", 1)
                    if unit == 1:
                        dpi_x, dpi_y = float(jd[0]), float(jd[1])
                    elif unit == 2:
                        dpi_x, dpi_y = float(jd[0]) * 2.54, float(jd[1]) * 2.54

            has_alpha = has_alpha or ("A" in img.mode or "transparency" in img.info)

            # Downsample for fast color & edge statistics on huge images (e.g. 900x400 mousepad)
            sample_img = img.copy()
            sample_img.thumbnail((800, 800))
            if "A" in sample_img.mode or "transparency" in sample_img.info:
                rgba = sample_img.convert("RGBA")
                arr = np.asarray(rgba, dtype=np.uint8)
                alpha_ch = arr[:, :, 3]
                trans_ratio = float(np.mean(alpha_ch < 250))
                has_transparent_pixels = trans_ratio > 0.001
                rgb_arr = arr[:, :, :3]
            else:
                has_transparent_pixels = False
                rgb_arr = np.asarray(sample_img.convert("RGB"), dtype=np.uint8)
                trans_ratio = 0.0

            mean_rgb = [round(float(x), 1) for x in rgb_arr.mean(axis=(0, 1))]
            std_rgb = [round(float(x), 1) for x in rgb_arr.std(axis=(0, 1))]
            luma = 0.299 * rgb_arr[:, :, 0] + 0.587 * rgb_arr[:, :, 1] + 0.114 * rgb_arr[:, :, 2]
            color_stats = {
                "mean_rgb": mean_rgb,
                "std_rgb": std_rgb,
                "mean_luminance_0_255": round(float(luma.mean()), 1),
                "transparent_pixel_ratio": round(trans_ratio, 4),
            }

            # Outer 3% edge strip inspection for bleed awareness
            sh, sw = rgb_arr.shape[:2]
            strip = max(2, int(min(sh, sw) * 0.03))
            border_pixels = np.concatenate([
                rgb_arr[:strip, :, :].reshape(-1, 3),
                rgb_arr[-strip:, :, :].reshape(-1, 3),
                rgb_arr[:, :strip, :].reshape(-1, 3),
                rgb_arr[:, -strip:, :].reshape(-1, 3),
            ], axis=0)
            white_border_ratio = float(np.mean(np.all(border_pixels >= 250, axis=1)))
            bleed_edge_stats = {
                "white_border_ratio": round(white_border_ratio, 4),
                "border_mean_rgb": [round(float(x), 1) for x in border_pixels.mean(axis=0)],
            }
    except Exception as exc:
        if ext not in (".psd", ".psb"):
            return {"ok": False, "status": "FAIL", "error": f"Failed to open image with PIL: {exc}"}

    # 1. File & Dimension check
    checks.append({
        "name": "file_readable",
        "status": "PASS" if (width > 0 and height > 0) else "FAIL",
        "detail": f"{ext.upper().lstrip('.')} {width}x{height} px, mode={color_mode}, pil_composite={pil_ok}",
    })

    # 2. Embedded DPI check
    if dpi_x is not None and dpi_y is not None:
        dpi_min = min(dpi_x, dpi_y)
        if dpi_min >= min_dpi - 0.5:
            checks.append({"name": "embedded_dpi", "status": "PASS", "detail": f"Embedded DPI {dpi_x:.1f}x{dpi_y:.1f} >= {min_dpi} DPI"})
        else:
            checks.append({"name": "embedded_dpi", "status": "FAIL", "detail": f"Embedded DPI {dpi_x:.1f}x{dpi_y:.1f} < required {min_dpi} DPI"})
    else:
        checks.append({"name": "embedded_dpi", "status": "WARN", "detail": "No embedded DPI metadata found (common in web-exported PNGs); verify effective DPI vs target mm."})

    # 3. Target mm vs pixel resolution check
    effective_dpi: list[float] | None = None
    expected_px: list[int] | None = None
    if target_width_mm > 0 and target_height_mm > 0:
        eff_x = width / (target_width_mm / MM_PER_INCH)
        eff_y = height / (target_height_mm / MM_PER_INCH)
        effective_dpi = [round(eff_x, 1), round(eff_y, 1)]
        expected_px = [mm_to_px(target_width_mm, min_dpi), mm_to_px(target_height_mm, min_dpi)]
        eff_min = min(eff_x, eff_y)
        aspect_actual = width / max(height, 1)
        aspect_target = target_width_mm / target_height_mm
        aspect_diff = abs(aspect_actual - aspect_target) / max(aspect_target, 1e-6)

        if eff_min >= min_dpi * 0.98:
            checks.append({
                "name": "effective_dpi_for_target_mm",
                "status": "PASS",
                "detail": f"Effective DPI {eff_x:.1f}x{eff_y:.1f} for {target_width_mm:g}x{target_height_mm:g}mm (min {min_dpi} DPI; expected >= {expected_px[0]}x{expected_px[1]} px)",
            })
        else:
            checks.append({
                "name": "effective_dpi_for_target_mm",
                "status": "FAIL",
                "detail": f"Effective DPI {eff_x:.1f}x{eff_y:.1f} is below {min_dpi} DPI for {target_width_mm:g}x{target_height_mm:g}mm (need >= {expected_px[0]}x{expected_px[1]} px, actual {width}x{height} px)",
            })

        if aspect_diff <= 0.03:
            checks.append({"name": "aspect_ratio", "status": "PASS", "detail": f"Aspect ratio {aspect_actual:.3f} matches target {aspect_target:.3f} (diff {aspect_diff * 100:.1f}%)"})
        else:
            checks.append({"name": "aspect_ratio", "status": "WARN", "detail": f"Aspect ratio {aspect_actual:.3f} differs from target {aspect_target:.3f} by {aspect_diff * 100:.1f}% — check bleed/trim framing."})

    # 4. Transparency / Alpha check
    if require_transparency:
        if has_alpha and (has_transparent_pixels is True or (ext in (".psd", ".psb") and has_alpha)):
            checks.append({"name": "transparency", "status": "PASS", "detail": f"Alpha channel present with transparent background (ratio={color_stats.get('transparent_pixel_ratio', 'n/a')})"})
        elif has_alpha and has_transparent_pixels is False:
            checks.append({"name": "transparency", "status": "WARN", "detail": "File has alpha channel but 0% transparent pixels — verify background layer is hidden for acrylic die-cut."})
        else:
            checks.append({"name": "transparency", "status": "FAIL", "detail": f"Transparency required for {preset or 'this SKU'}, but image mode is {color_mode} (no alpha)."})
    else:
        checks.append({
            "name": "transparency",
            "status": "PASS",
            "detail": f"has_alpha={has_alpha}, transparent_pixels={has_transparent_pixels} (transparency not required)",
        })

    # 5. Bleed border coverage heuristic (for full-bleed non-transparent SKUs)
    if bleed_mm > 0 and not require_transparency and bleed_edge_stats:
        wb = bleed_edge_stats["white_border_ratio"]
        if wb > 0.95:
            checks.append({
                "name": "bleed_edge_coverage",
                "status": "WARN",
                "detail": f"{wb * 100:.1f}% of outer 3% border is pure white — confirm background artwork extends into the {bleed_mm:g}mm bleed unless white margin is intentional.",
            })
        else:
            checks.append({
                "name": "bleed_edge_coverage",
                "status": "PASS",
                "detail": f"Outer 3% bleed border has active artwork/color (pure-white ratio {wb * 100:.1f}%).",
            })

    # 6. Color mode advisory
    if color_mode in ("RGB", "RGBA", "CMYK"):
        note = "CMYK print-ready." if color_mode == "CMYK" else "RGB working mode (ideal for UV/DTF/sublimation; convert to CMYK Japan Color 2001 Coated for offset print if requested by factory)."
        checks.append({"name": "color_mode", "status": "PASS", "detail": f"{color_mode}: {note}"})
    else:
        checks.append({"name": "color_mode", "status": "WARN", "detail": f"Unusual color mode {color_mode} — convert to RGB or CMYK before factory submission."})

    # Overall status
    statuses = [c["status"] for c in checks]
    overall = "FAIL" if "FAIL" in statuses else ("WARN" if "WARN" in statuses else "PASS")

    return {
        "ok": True,
        "status": overall,
        "file_path": str(p),
        "preset": preset or None,
        "metrics": {
            "width_px": width,
            "height_px": height,
            "file_size_bytes": p.stat().st_size,
            "embedded_dpi": [round(dpi_x, 1), round(dpi_y, 1)] if (dpi_x and dpi_y) else None,
            "effective_dpi": effective_dpi,
            "target_mm": [target_width_mm, target_height_mm] if (target_width_mm and target_height_mm) else None,
            "expected_px_at_min_dpi": expected_px,
            "color_mode": color_mode,
            "has_alpha": has_alpha,
            "has_transparent_pixels": has_transparent_pixels,
            "psd_header": psd_meta,
            "color_stats": color_stats,
            "bleed_edge_stats": bleed_edge_stats,
        },
        "checks": checks,
    }


@mcp.tool()
def merch_build_moodboard(
    image_paths: list[str],
    output_path: str,
    title: str = "RoboMaster x GSR Merch Moodboard",
    palette_hexes: list[str] | None = None,
    palette_name: str = "",
    columns: int = 3,
    tile_width: int = 480,
    tile_height: int = 360,
    labels: list[str] | None = None,
) -> dict[str, Any]:
    """
    Compose a labeled dark-studio grid contact sheet / moodboard PNG from selected
    asset paths + an optional hex color swatch strip at the bottom.
    """
    if not image_paths:
        return {"ok": False, "error": "image_paths must contain at least one image path."}

    cols = max(1, min(int(columns), 8))
    tw = max(160, min(int(tile_width), 1200))
    th = max(120, min(int(tile_height), 1200))
    pad = 24
    caption_h = 46
    header_h = 96

    # Resolve swatches
    swatches: list[tuple[str, str]] = []  # (label, #RRGGBB)
    if palette_hexes:
        for hx in palette_hexes:
            try:
                nh = normalize_hex(hx)
                swatches.append((nh, nh))
            except ValueError:
                continue
    elif palette_name:
        palettes, _ = _load_normalized_palettes(DEFAULT_PALETTES_PATH)
        for k, sw_list in palettes.items():
            if palette_name.lower() in k.lower() or palette_name.lower() in ("all", "master"):
                for sw in sw_list[:10]:
                    swatches.append((sw["name"], sw["hex"]))
                if palette_name.lower() not in ("all", "master"):
                    break
        swatches = swatches[:12]

    swatch_bar_h = 104 if swatches else 0

    # Load valid images
    loaded: list[tuple[Image.Image, str, str]] = []
    skipped: list[dict[str, str]] = []
    for idx, raw_p in enumerate(image_paths):
        p = Path(raw_p)
        if not p.is_absolute():
            p = WORKSPACE_ROOT / p
        if not p.exists():
            skipped.append({"path": raw_p, "reason": "file not found"})
            continue
        try:
            with Image.open(p) as im:
                orig_size = f"{im.width}x{im.height}"
                rgb = im.convert("RGB")
                lbl = labels[idx] if (labels and idx < len(labels) and labels[idx]) else p.name
                loaded.append((rgb, lbl, orig_size))
        except Exception as exc:
            skipped.append({"path": raw_p, "reason": str(exc)})

    if not loaded:
        return {"ok": False, "error": "No valid images could be loaded.", "skipped": skipped}

    rows = math.ceil(len(loaded) / cols)
    canvas_w = pad + cols * (tw + pad)
    canvas_h = header_h + pad + rows * (th + caption_h + pad) + swatch_bar_h + pad

    bg_color = (18, 22, 27)       # RM Carbon Black #12161B
    card_bg = (28, 34, 42)
    border_col = (58, 66, 77)
    teal = (57, 197, 187)         # #39C5BB
    rm_red = (230, 0, 18)         # #E60012

    canvas = Image.new("RGB", (canvas_w, canvas_h), bg_color)
    draw = ImageDraw.Draw(canvas)

    # Top racing accent bar
    draw.rectangle([0, 0, int(canvas_w * 0.72), 6], fill=teal)
    draw.rectangle([int(canvas_w * 0.72), 0, canvas_w, 6], fill=rm_red)

    font_title = _load_font(30, bold=True)
    font_sub = _load_font(16, bold=False)
    font_label = _load_font(15, bold=True)
    font_meta = _load_font(13, bold=False)

    draw.text((pad, 22), title, fill=(242, 246, 250), font=font_title)
    subtitle = f"{len(loaded)} assets  |  {len(swatches)} swatches  |  Generated {datetime.date.today().isoformat()} by merch-tools-mcp"
    draw.text((pad, 62), subtitle, fill=(155, 168, 182), font=font_sub)

    # Render tiles
    for idx, (im, lbl, orig_size) in enumerate(loaded):
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (tw + pad)
        y0 = header_h + pad + r * (th + caption_h + pad)

        # Card container
        draw.rounded_rectangle([x0, y0, x0 + tw, y0 + th + caption_h], radius=10, fill=card_bg, outline=border_col, width=1)

        # Fit image inside tile preserving aspect ratio
        fitted = ImageOps.contain(im, (tw - 12, th - 12), method=Image.Resampling.LANCZOS)
        ix = x0 + (tw - fitted.width) // 2
        iy = y0 + (th - fitted.height) // 2
        canvas.paste(fitted, (ix, iy))

        # Caption area
        short_lbl = lbl if len(lbl) <= 44 else (lbl[:41] + "...")
        draw.text((x0 + 12, y0 + th + 6), short_lbl, fill=(235, 240, 245), font=font_label)
        draw.text((x0 + 12, y0 + th + 26), orig_size, fill=(135, 195, 190), font=font_meta)

    # Render swatch strip at bottom
    if swatches:
        sy = canvas_h - swatch_bar_h - pad + 8
        draw.text((pad, sy - 2), "COLOR PALETTE SWATCHES", fill=(165, 178, 192), font=font_meta)
        bar_y0 = sy + 20
        bar_h = 68
        total_w = canvas_w - 2 * pad
        gap = 8
        sw_w = max(40, (total_w - gap * (len(swatches) - 1)) // len(swatches))
        for i, (sname, hx) in enumerate(swatches):
            sx0 = pad + i * (sw_w + gap)
            sx1 = min(canvas_w - pad, sx0 + sw_w)
            rgb = hex_to_rgb(hx)
            draw.rounded_rectangle([sx0, bar_y0, sx1, bar_y0 + bar_h], radius=8, fill=rgb, outline=(80, 90, 102), width=1)
            lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
            fg = (18, 22, 27) if lum > 145 else (245, 248, 250)
            draw.text((sx0 + 8, bar_y0 + 12), hx, fill=fg, font=font_label)
            short_sn = sname if len(sname) <= 16 else (sname[:14] + "..")
            if short_sn != hx:
                draw.text((sx0 + 8, bar_y0 + 36), short_sn, fill=fg, font=font_meta)

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG", dpi=(150, 150))

    return {
        "ok": True,
        "output_path": str(out_path),
        "canvas_px": [canvas_w, canvas_h],
        "images_included": len(loaded),
        "images_skipped": skipped,
        "swatch_count": len(swatches),
        "size_bytes": out_path.stat().st_size,
    }


def _find_csp_executables() -> tuple[Path | None, Path | None]:
    paint_exe = next((p for p in CSP_CANDIDATE_PATHS if p.exists()), None)
    if paint_exe is None:
        base = _CSP_ROOT
        if base.exists():
            found = list(base.rglob("CLIPStudioPaint.exe"))
            if found:
                paint_exe = found[0]
    hub_exe = next((p for p in CSP_HUB_CANDIDATE_PATHS if p.exists()), None)
    return paint_exe, hub_exe


@mcp.tool()
def merch_open_in_csp(
    file_path: str = "",
    check_only: bool = False,
) -> dict[str, Any]:
    """
    Check CLIP STUDIO PAINT installation status/path, or cleanly open a PSD/PNG/CLIP
    artwork file in CLIP STUDIO PAINT (detached process, safe for MCP stdio).
    """
    paint_exe, hub_exe = _find_csp_executables()
    status_info: dict[str, Any] = {
        "ok": True,
        "csp_installed": paint_exe is not None,
        "clip_studio_paint_exe": str(paint_exe) if paint_exe else None,
        "clip_studio_hub_exe": str(hub_exe) if hub_exe else None,
        "supported_extensions": sorted(CSP_SUPPORTED_EXTS),
    }

    if check_only or not file_path.strip():
        status_info["action"] = "status_check"
        return status_info

    if paint_exe is None:
        status_info["ok"] = False
        status_info["error"] = "CLIPStudioPaint.exe not found on this machine."
        return status_info

    target = Path(file_path)
    if not target.is_absolute():
        target = WORKSPACE_ROOT / target
    if not target.exists():
        status_info["ok"] = False
        status_info["error"] = f"Target file not found: {target}"
        return status_info

    if target.suffix.lower() not in CSP_SUPPORTED_EXTS:
        status_info["ok"] = False
        status_info["error"] = f"Unsupported file extension {target.suffix!r} for CLIP STUDIO PAINT."
        return status_info

    try:
        creationflags = 0
        if os.name == "nt":
            creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        proc = subprocess.Popen(
            [str(paint_exe), str(target)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=creationflags,
        )
        status_info["action"] = "launched"
        status_info["opened_file"] = str(target)
        status_info["pid"] = proc.pid
        return status_info
    except Exception as exc:
        status_info["ok"] = False
        status_info["error"] = f"Failed to launch CLIP STUDIO PAINT: {exc}"
        return status_info


if __name__ == "__main__":
    mcp.run(transport="stdio")
