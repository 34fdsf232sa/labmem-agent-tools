"""Headless slicing with OrcaSlicer or Bambu Studio CLI. Resolves preset names into flat JSON.

The slicer CLI's --load-settings / --load-filaments only accept fully-resolved preset JSON.
System presets are stored as `inherits` chains under <install>/resources/profiles/<Vendor>/,
so this script flattens them first, runs the slice, and prints time/filament estimates.

  python slice_model.py --slicer orca  --model part.stl --out outdir \
      --machine "Bambu Lab P1S 0.4 nozzle" --process "0.20mm Standard @BBL X1C" \
      --filament "Bambu PLA Basic @BBL X1C" [--vendor BBL] [--3mf] [--orient] [--no-arrange]
      [--set key=value ...]  (override flattened process keys, e.g. --set sparse_infill_density=25%)

--machine/--process/--filament take a system preset name OR a path to a user preset .json
(user presets live in %APPDATA%\\OrcaSlicer\\user\\<id>\\{machine,process,filament}\\).
--list machine|process|filament [--grep text] lists available system preset names.
Output: <out>/plate_1.gcode (or <out>/<model>.gcode.3mf with --3mf) + a JSON summary on stdout.
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile

SLICERS = {
    "orca": r"D:\OrcaSlicer\orca-slicer.exe",
    "bambu": r"D:\Bambu Studio\bambu-studio.exe",
}


def profiles_root(exe):
    return os.path.join(os.path.dirname(exe), "resources", "profiles")


def index_profiles(root):
    idx = {}
    for path in glob.glob(os.path.join(root, "*", "**", "*.json"), recursive=True):
        try:
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and "name" in d and d.get("type") in ("machine", "process", "filament",
                                                                     "machine_model"):
            vendor = os.path.relpath(path, root).split(os.sep)[0]
            idx.setdefault((d["type"], d["name"]), []).append((vendor, path))
    return idx


def resolve(idx, kind, name_or_path, vendor):
    if os.path.isfile(name_or_path):
        with open(name_or_path, encoding="utf-8") as fh:
            d = json.load(fh)
    else:
        cands = idx.get((kind, name_or_path))
        if not cands:
            raise SystemExit("preset not found: %s %r (use --list %s)" % (kind, name_or_path, kind))
        cands.sort(key=lambda c: (c[0] != vendor, c[0] != "OrcaFilamentLibrary"))
        with open(cands[0][1], encoding="utf-8") as fh:
            d = json.load(fh)
    parent = d.get("inherits")
    if parent:
        base = resolve(idx, kind, parent, vendor)
        base.update(d)
        d = base
    d.pop("inherits", None)
    return d


def parse_gcode_stats(text):
    stats = {}
    pats = {
        "time_normal": r";\s*estimated printing time \(normal mode\)\s*=\s*(.+)",
        "total_time": r";\s*total estimated time:\s*(.+)",
        "model_time": r";\s*model printing time:\s*([^;]+)",
        "filament_mm": r";\s*filament used \[mm\]\s*=\s*(.+)",
        "filament_cm3": r";\s*filament used \[cm3\]\s*=\s*(.+)",
        "filament_g": r";\s*(?:total )?filament used \[g\]\s*=\s*(.+)",
        "filament_cost": r";\s*(?:total )?filament cost\s*=\s*(.+)",
        "layers": r";\s*total layer number:\s*(\d+)",
    }
    for k, p in pats.items():
        m = re.search(p, text)
        if m:
            stats[k] = m.group(1).strip()
    return stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slicer", default="orca", choices=list(SLICERS))
    ap.add_argument("--exe", default="")
    ap.add_argument("--vendor", default="BBL")
    ap.add_argument("--model", nargs="*", default=[])
    ap.add_argument("--out", default="slice_out")
    ap.add_argument("--machine", default="Bambu Lab P1S 0.4 nozzle")
    ap.add_argument("--process", default="0.20mm Standard @BBL X1C")
    ap.add_argument("--filament", action="append", default=[])
    ap.add_argument("--set", action="append", default=[])
    ap.add_argument("--3mf", dest="three_mf", action="store_true")
    ap.add_argument("--orient", action="store_true")
    ap.add_argument("--no-arrange", dest="arrange", action="store_false",
                    help="keep model XY as-is (default arranges onto plate centre)")
    ap.add_argument("--list", default="")
    ap.add_argument("--grep", default="")
    ap.add_argument("--timeout", type=int, default=600)
    a = ap.parse_args()
    exe = a.exe or SLICERS[a.slicer]
    idx = index_profiles(profiles_root(exe))

    if a.list:
        for (kind, name), cands in sorted(idx.items()):
            if kind == a.list and a.grep.lower() in name.lower():
                with open(cands[0][1], encoding="utf-8") as fh:
                    inst = json.load(fh).get("instantiation", "true")
                if inst == "true":  # skip abstract @base/common parents
                    print("%-18s %s" % (cands[0][0], name))
        return 0
    if not a.model:
        raise SystemExit("--model required")

    filaments = a.filament or ["Bambu PLA Basic @BBL X1C"]
    tmp = tempfile.mkdtemp(prefix="slice_")
    machine = resolve(idx, "machine", a.machine, a.vendor)
    process = resolve(idx, "process", a.process, a.vendor)
    for kv in a.set:
        k, _, v = kv.partition("=")
        process[k] = v
    # CLI rejects presets whose compatible_printers list lacks the machine name; make it explicit
    mname = machine.get("name", "")
    process["compatible_printers"] = sorted(set(process.get("compatible_printers") or []) | {mname})
    process["compatible_printers_condition"] = ""
    paths = {}
    for kind, d in (("machine", machine), ("process", process)):
        paths[kind] = os.path.join(tmp, kind + ".json")
        with open(paths[kind], "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    fil_paths = []
    for i, f in enumerate(filaments):
        d = resolve(idx, "filament", f, a.vendor)
        d["compatible_printers"] = sorted(set(d.get("compatible_printers") or []) | {mname})
        d["compatible_printers_condition"] = ""
        p = os.path.join(tmp, "filament_%d.json" % i)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
        fil_paths.append(p)

    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    cmd = [exe, "--debug", "2", "--slice", "0", "--outputdir", out,
           "--load-settings", paths["machine"] + ";" + paths["process"],
           "--load-filaments", ";".join(fil_paths),
           "--orient", "1" if a.orient else "0", "--arrange", "1" if a.arrange else "0",
           "--ensure-on-bed"]
    if a.three_mf:
        base = os.path.splitext(os.path.basename(a.model[0]))[0]
        cmd += ["--export-3mf", base + ".gcode.3mf"]
    cmd += [os.path.abspath(m) for m in a.model]
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=a.timeout)

    summary = {"returncode": proc.returncode, "outdir": out, "cmd": cmd}
    rj = os.path.join(out, "result.json")
    if os.path.exists(rj):
        with open(rj, encoding="utf-8") as fh:
            summary["result_json"] = json.load(fh)
    gcodes = glob.glob(os.path.join(out, "*.gcode"))
    for g3 in glob.glob(os.path.join(out, "*.3mf")):
        with zipfile.ZipFile(g3) as z:
            for n in z.namelist():
                if n.endswith(".gcode"):
                    target = os.path.join(out, os.path.basename(n))
                    with open(target, "wb") as fh:
                        fh.write(z.read(n))
                    gcodes.append(target)
                if n.endswith("slice_info.config"):
                    info = z.read(n).decode("utf-8", "replace")
                    summary["slice_info"] = dict(re.findall(r'key="(prediction|weight)" value="([^"]*)"',
                                                            info))
    summary["gcode"] = []
    for g in sorted(set(gcodes)):
        with open(g, encoding="utf-8", errors="replace") as fh:
            txt = fh.read()
        summary["gcode"].append({"file": g, "bytes": len(txt), **parse_gcode_stats(txt)})
    if proc.returncode != 0 or not summary["gcode"]:
        summary["stderr_tail"] = (proc.stdout + proc.stderr)[-3000:]
    print(json.dumps(summary, indent=1, ensure_ascii=False))
    return 0 if summary["gcode"] else 1


if __name__ == "__main__":
    sys.exit(main())
