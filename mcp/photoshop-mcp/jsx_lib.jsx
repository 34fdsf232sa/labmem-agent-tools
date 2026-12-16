// jsx_lib.jsx - Reusable ES3 ExtendScript helper library for Adobe Photoshop 2025 MCP
// Strict ES3, ASCII only. All UTF-8 strings (e.g. Chinese copy) are read via psReadUtf8()
// or encoded as \uXXXX escapes, and all return values are ASCII-escaped JSON via psToJson().

var PS_LIB_VERSION = "1.0.0";

function psInitUnits() {
    app.displayDialogs = DialogModes.NO;
    app.preferences.rulerUnits = Units.PIXELS;
    app.preferences.typeUnits = TypeUnits.PIXELS;
}

function psT(s) { return stringIDToTypeID(s); }
function psC(s) { return charIDToTypeID(s); }
function psTrim(s) { return String(s).replace(/^\s+|\s+$/g, ""); }

function psMmToPx(mm, dpi) {
    return Math.round((Number(mm) / 25.4) * Number(dpi));
}

function psPxToMm(px, dpi) {
    return Math.round(((Number(px) / Number(dpi)) * 25.4) * 100) / 100;
}

// Photoshop routes "px" UnitValues through 72 ppi, causing 4.17x oversize at 300 ppi.
// Always convert pixel sizes to points via n * 72 / doc.resolution.
function psPX(doc, n) {
    return new UnitValue(Number(n) * 72.0 / Number(doc.resolution), "pt");
}

// ---- ES3 ASCII-safe JSON serializer ----
function psEscapeJsonStr(s) {
    var out = '"';
    for (var i = 0; i < s.length; i++) {
        var ch = s.charAt(i);
        var code = s.charCodeAt(i);
        if (ch === '\\') out += '\\\\';
        else if (ch === '"') out += '\\"';
        else if (ch === '\b') out += '\\b';
        else if (ch === '\f') out += '\\f';
        else if (ch === '\n') out += '\\n';
        else if (ch === '\r') out += '\\r';
        else if (ch === '\t') out += '\\t';
        else if (code < 0x20 || code > 0x7E) {
            var h = code.toString(16);
            while (h.length < 4) h = "0" + h;
            out += "\\u" + h;
        } else {
            out += ch;
        }
    }
    return out + '"';
}

function psToJson(val) {
    if (val === null || val === undefined) return "null";
    var t = typeof val;
    if (t === "boolean") return val ? "true" : "false";
    if (t === "number") {
        if (isNaN(val) || !isFinite(val)) return "null";
        return String(val);
    }
    if (t === "string") return psEscapeJsonStr(val);
    if (val instanceof Array) {
        var parts = [];
        for (var i = 0; i < val.length; i++) {
            parts.push(psToJson(val[i]));
        }
        return "[" + parts.join(",") + "]";
    }
    if (t === "object") {
        var pairs = [];
        for (var k in val) {
            if (val.hasOwnProperty(k)) {
                var v = val[k];
                if (typeof v !== "function" && v !== undefined) {
                    pairs.push(psEscapeJsonStr(String(k)) + ":" + psToJson(v));
                }
            }
        }
        return "{" + pairs.join(",") + "}";
    }
    return psEscapeJsonStr(String(val));
}

// ---- UTF-8 file reading ----
function psReadUtf8(path) {
    var f = new File(path);
    if (!f.exists) throw new Error("UTF-8 text file not found: " + path);
    f.encoding = "UTF-8";
    f.open("r");
    var s = f.read();
    f.close();
    if (s && s.length > 0 && s.charCodeAt(0) === 0xFEFF) {
        s = s.substr(1);
    }
    return s;
}

// ---- Color helpers ----
function psParseHex(hex) {
    var s = String(hex || "#000000").replace(/^#/, "");
    if (s.length === 3) {
        s = s.charAt(0) + s.charAt(0) + s.charAt(1) + s.charAt(1) + s.charAt(2) + s.charAt(2);
    }
    if (s.length !== 6) s = "000000";
    return {
        r: parseInt(s.substr(0, 2), 16) || 0,
        g: parseInt(s.substr(2, 2), 16) || 0,
        b: parseInt(s.substr(4, 2), 16) || 0
    };
}

function psRgb(hex) {
    var p = psParseHex(hex);
    var c = new SolidColor();
    c.rgb.red = p.r;
    c.rgb.green = p.g;
    c.rgb.blue = p.b;
    return c;
}

function psRgbDesc(hex) {
    var p = psParseHex(hex);
    var d = new ActionDescriptor();
    d.putDouble(psC("Rd  "), p.r);
    d.putDouble(psC("Grn "), p.g);
    d.putDouble(psC("Bl  "), p.b);
    return d;
}

// ---- Document & Layer lookup ----
function psGetDoc(docName) {
    if (app.documents.length === 0) {
        throw new Error("No open document in Photoshop.");
    }
    if (!docName) {
        return app.activeDocument;
    }
    var target = String(docName);
    var targetLower = target.toLowerCase();
    for (var i = 0; i < app.documents.length; i++) {
        var d = app.documents[i];
        if (d.name === target || d.name.toLowerCase() === targetLower) {
            app.activeDocument = d;
            return d;
        }
    }
    throw new Error("Document not found: " + target);
}

function psDocModeStr(doc) {
    var m = doc.mode;
    if (m === DocumentMode.RGB) return "RGB";
    if (m === DocumentMode.CMYK) return "CMYK";
    if (m === DocumentMode.GRAYSCALE) return "GRAYSCALE";
    if (m === DocumentMode.LAB) return "LAB";
    if (m === DocumentMode.BITMAP) return "BITMAP";
    return String(m);
}

function psLayerBoundsPx(layer) {
    try {
        var b = layer.bounds;
        var x0 = Math.round(b[0].as("px") * 10) / 10;
        var y0 = Math.round(b[1].as("px") * 10) / 10;
        var x1 = Math.round(b[2].as("px") * 10) / 10;
        var y1 = Math.round(b[3].as("px") * 10) / 10;
        return [x0, y0, x1, y1];
    } catch (e) {
        return [0, 0, 0, 0];
    }
}

function psLayerKindStr(layer) {
    if (layer.typename === "LayerSet") return "GROUP";
    try {
        var k = layer.kind;
        if (k === LayerKind.TEXT) return "TEXT";
        if (k === LayerKind.SMARTOBJECT) return "SMART_OBJECT";
        if (k === LayerKind.SOLIDFILL) return "SHAPE_SOLID";
        if (k === LayerKind.GRADIENTFILL) return "GRADIENT_FILL";
        if (k === LayerKind.PATTERNFILL) return "PATTERN_FILL";
        if (k === LayerKind.NORMAL) return "PIXEL";
        return String(k).replace("LayerKind.", "");
    } catch (e) {
        return "UNKNOWN";
    }
}

function psBlendModeStr(layer) {
    try {
        return String(layer.blendMode).replace("BlendMode.", "");
    } catch (e) {
        return "NORMAL";
    }
}

function psParseBlendMode(name) {
    var k = String(name || "NORMAL").toUpperCase().replace(/[\s_-]+/g, "");
    if (k === "NORMAL") return BlendMode.NORMAL;
    if (k === "PASSTHROUGH") return BlendMode.PASSTHROUGH;
    if (k === "MULTIPLY") return BlendMode.MULTIPLY;
    if (k === "SCREEN") return BlendMode.SCREEN;
    if (k === "OVERLAY") return BlendMode.OVERLAY;
    if (k === "DARKEN") return BlendMode.DARKEN;
    if (k === "LIGHTEN") return BlendMode.LIGHTEN;
    if (k === "SOFTLIGHT") return BlendMode.SOFTLIGHT;
    if (k === "HARDLIGHT") return BlendMode.HARDLIGHT;
    if (k === "COLORBURN") return BlendMode.COLORBURN;
    if (k === "COLORDODGE") return BlendMode.COLORDODGE;
    if (k === "LINEARBURN") return BlendMode.LINEARBURN;
    if (k === "LINEARDODGE") return BlendMode.LINEARDODGE;
    if (k === "LINEARLIGHT") return BlendMode.LINEARLIGHT;
    if (k === "VIVIDLIGHT") return BlendMode.VIVIDLIGHT;
    if (k === "PINLIGHT") return BlendMode.PINLIGHT;
    if (k === "DIFFERENCE") return BlendMode.DIFFERENCE;
    if (k === "EXCLUSION") return BlendMode.EXCLUSION;
    if (k === "HUE") return BlendMode.HUE;
    if (k === "SATURATION") return BlendMode.SATURATION;
    if (k === "COLOR" || k === "COLORBLEND") return BlendMode.COLORBLEND;
    if (k === "LUMINOSITY") return BlendMode.LUMINOSITY;
    if (k === "DISSOLVE") return BlendMode.DISSOLVE;
    throw new Error("Unsupported blend mode: " + name);
}

function psBlendModeCharID(name) {
    var k = String(name || "NORMAL").toUpperCase().replace(/[\s_-]+/g, "");
    var map = {
        "NORMAL": "Nrml",
        "MULTIPLY": "Mltp",
        "SCREEN": "Scrn",
        "OVERLAY": "Ovrl",
        "DARKEN": "Drkn",
        "LIGHTEN": "Lghn",
        "SOFTLIGHT": "SftL",
        "HARDLIGHT": "HrdL",
        "COLORBURN": "CBrn",
        "COLORDODGE": "CDdg",
        "DIFFERENCE": "Dfrn",
        "EXCLUSION": "Xclu",
        "HUE": "H   ",
        "SATURATION": "Strt",
        "COLOR": "Clr ",
        "LUMINOSITY": "Lmns"
    };
    return map[k] || "Nrml";
}

function psWalkLayers(container, prefix) {
    var arr = [];
    for (var i = 0; i < container.layers.length; i++) {
        var l = container.layers[i];
        var lPath = prefix ? (prefix + "/" + l.name) : l.name;
        var b = psLayerBoundsPx(l);
        var kind = psLayerKindStr(l);
        var info = {
            index: i,
            name: l.name,
            path: lPath,
            kind: kind,
            visible: l.visible,
            opacity: Math.round(l.opacity * 10) / 10,
            blend_mode: psBlendModeStr(l),
            grouped: (l.typename === "ArtLayer") ? !!l.grouped : false,
            is_background: (l.typename === "ArtLayer") ? !!l.isBackgroundLayer : false,
            bounds: b,
            width: Math.round((b[2] - b[0]) * 10) / 10,
            height: Math.round((b[3] - b[1]) * 10) / 10
        };
        if (l.typename === "ArtLayer") {
            try { info.fill_opacity = Math.round(l.fillOpacity * 10) / 10; } catch (e) {}
            if (kind === "TEXT") {
                try {
                    info.text_contents = l.textItem.contents;
                    info.font = l.textItem.font;
                } catch (e2) {}
            }
        }
        if (l.typename === "LayerSet") {
            info.children = psWalkLayers(l, lPath);
        }
        arr.push(info);
    }
    return arr;
}

// Find layer by exact path ("GROUP/Child") or recursive name search
function psFindLayer(container, target) {
    var t = String(target || "");
    if (!t) return null;
    if (t.indexOf("/") >= 0) {
        var parts = t.split("/");
        var cur = container;
        for (var p = 0; p < parts.length; p++) {
            var seg = parts[p];
            var found = null;
            for (var i = 0; i < cur.layers.length; i++) {
                if (cur.layers[i].name === seg) {
                    found = cur.layers[i];
                    break;
                }
            }
            if (!found) return null;
            if (p === parts.length - 1) return found;
            if (found.typename !== "LayerSet") return null;
            cur = found;
        }
        return null;
    }
    // Depth-first search by exact name
    for (var j = 0; j < container.layers.length; j++) {
        var l = container.layers[j];
        if (l.name === t) return l;
        if (l.typename === "LayerSet") {
            var sub = psFindLayer(l, t);
            if (sub) return sub;
        }
    }
    return null;
}

function psEnsureGroup(doc, groupPath) {
    if (!groupPath) return null;
    var parts = String(groupPath).split("/");
    var cur = doc;
    for (var i = 0; i < parts.length; i++) {
        var seg = psTrim(parts[i]);
        if (!seg) continue;
        var found = null;
        for (var j = 0; j < cur.layerSets.length; j++) {
            if (cur.layerSets[j].name === seg) {
                found = cur.layerSets[j];
                break;
            }
        }
        if (!found) {
            found = cur.layerSets.add();
            found.name = seg;
        }
        cur = found;
    }
    return cur;
}

function psAdoptLayer(layer, targetGroup) {
    if (targetGroup && layer !== targetGroup) {
        layer.move(targetGroup, ElementPlacement.INSIDE);
    }
    return layer;
}

// ---- Guides ----
function psAddGuide(doc, orientation, posPx) {
    var dir = (String(orientation).toUpperCase() === "H" || String(orientation).toUpperCase() === "HORIZONTAL")
        ? Direction.HORIZONTAL : Direction.VERTICAL;
    doc.guides.add(dir, new UnitValue(Number(posPx), "px"));
}

function psAddMarginGuides(doc, marginPx) {
    var w = doc.width.as("px");
    var h = doc.height.as("px");
    if (marginPx <= 0 || marginPx * 2 >= w || marginPx * 2 >= h) return;
    psAddGuide(doc, "V", marginPx);
    psAddGuide(doc, "V", w - marginPx);
    psAddGuide(doc, "H", marginPx);
    psAddGuide(doc, "H", h - marginPx);
}

// ---- Vector shapes ----
function psMakeCornerPoint(x, y) {
    var p = new PathPointInfo();
    p.kind = PointKind.CORNERPOINT;
    p.anchor = [x, y];
    p.leftDirection = [x, y];
    p.rightDirection = [x, y];
    return p;
}

function psPolySubPath(pts, closed) {
    var arr = [];
    for (var i = 0; i < pts.length; i++) {
        arr.push(psMakeCornerPoint(pts[i][0], pts[i][1]));
    }
    var sp = new SubPathInfo();
    sp.operation = ShapeOperation.SHAPEXOR;
    sp.closed = (closed !== false);
    sp.entireSubPath = arr;
    return sp;
}

function psRectPts(x0, y0, x1, y1) {
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]];
}

function psRoundedRectSubPath(x0, y0, x1, y1, r) {
    var w = x1 - x0;
    var h = y1 - y0;
    var rad = Math.min(Number(r) || 0, Math.abs(w) / 2, Math.abs(h) / 2);
    if (rad <= 0.5) {
        return psPolySubPath(psRectPts(x0, y0, x1, y1), true);
    }
    var k = 0.55228475 * rad;
    var pts = [];

    // Note: in Photoshop PathPointInfo, rightDirection points toward PREVIOUS anchor (incoming)
    // and leftDirection points toward NEXT anchor (outgoing).
    function bezPt(ax, ay, inX, inY, outX, outY) {
        var p = new PathPointInfo();
        p.kind = PointKind.CORNERPOINT;
        p.anchor = [ax, ay];
        p.rightDirection = [inX, inY];
        p.leftDirection = [outX, outY];
        return p;
    }

    // Clockwise from top-left horizontal tangent
    pts.push(bezPt(x0 + rad, y0, x0 + rad - k, y0, x0 + rad, y0));
    pts.push(bezPt(x1 - rad, y0, x1 - rad, y0, x1 - rad + k, y0));
    pts.push(bezPt(x1, y0 + rad, x1, y0 + rad - k, x1, y0 + rad));
    pts.push(bezPt(x1, y1 - rad, x1, y1 - rad, x1, y1 - rad + k));
    pts.push(bezPt(x1 - rad, y1, x1 - rad + k, y1, x1 - rad, y1));
    pts.push(bezPt(x0 + rad, y1, x0 + rad, y1, x0 + rad - k, y1));
    pts.push(bezPt(x0, y1 - rad, x0, y1 - rad + k, x0, y1 - rad));
    pts.push(bezPt(x0, y0 + rad, x0, y0 + rad, x0, y0 + rad - k));

    var sp = new SubPathInfo();
    sp.operation = ShapeOperation.SHAPEXOR;
    sp.closed = true;
    sp.entireSubPath = pts;
    return sp;
}

function psEllipseSubPath(cx, cy, rx, ry) {
    var kx = 0.55228475 * rx;
    var ky = 0.55228475 * ry;

    function smoothPt(ax, ay, inX, inY, outX, outY) {
        var p = new PathPointInfo();
        p.kind = PointKind.SMOOTHPOINT;
        p.anchor = [ax, ay];
        p.rightDirection = [inX, inY];
        p.leftDirection = [outX, outY];
        return p;
    }

    // Clockwise: Top -> Right -> Bottom -> Left
    var pts = [
        smoothPt(cx, cy - ry, cx - kx, cy - ry, cx + kx, cy - ry),
        smoothPt(cx + rx, cy, cx + rx, cy - ky, cx + rx, cy + ky),
        smoothPt(cx, cy + ry, cx + kx, cy + ry, cx - kx, cy + ry),
        smoothPt(cx - rx, cy, cx - rx, cy + ky, cx - rx, cy - ky)
    ];
    var sp = new SubPathInfo();
    sp.operation = ShapeOperation.SHAPEXOR;
    sp.closed = true;
    sp.entireSubPath = pts;
    return sp;
}

function psRegularPolygonPts(cx, cy, r, sides, rotationDeg) {
    var n = Math.max(3, parseInt(sides, 10) || 6);
    var rot = ((Number(rotationDeg) || 0) * Math.PI) / 180.0;
    var a = [];
    for (var i = 0; i < n; i++) {
        var t = rot + (2 * Math.PI * i) / n;
        a.push([
            Math.round((cx + r * Math.cos(t)) * 10) / 10,
            Math.round((cy + r * Math.sin(t)) * 10) / 10
        ]);
    }
    return a;
}

// Photoshop pathItems.add() always interprets PathPointInfo coordinates in 72-ppi points,
// regardless of rulerUnits. Scale canvas pixel coordinates by 72 / doc.resolution.
function psScaleSubPathsToPoints(doc, subpaths) {
    var scale = 72.0 / Number(doc.resolution);
    var out = [];
    for (var i = 0; i < subpaths.length; i++) {
        var src = subpaths[i];
        var pts = [];
        for (var j = 0; j < src.entireSubPath.length; j++) {
            var sp = src.entireSubPath[j];
            var np = new PathPointInfo();
            np.kind = sp.kind;
            np.anchor = [sp.anchor[0] * scale, sp.anchor[1] * scale];
            np.leftDirection = [sp.leftDirection[0] * scale, sp.leftDirection[1] * scale];
            np.rightDirection = [sp.rightDirection[0] * scale, sp.rightDirection[1] * scale];
            pts.push(np);
        }
        var nsp = new SubPathInfo();
        nsp.operation = src.operation;
        nsp.closed = src.closed;
        nsp.entireSubPath = pts;
        out.push(nsp);
    }
    return out;
}

function psCreateShapeLayer(doc, name, subpaths, fillHex, strokeSpec, fillOpacity, targetGroup) {
    var tmpName = "tmp_psmcp_" + (new Date().getTime()) + "_" + Math.floor(Math.random() * 10000);
    var ptSubPaths = psScaleSubPathsToPoints(doc, subpaths);
    var path = doc.pathItems.add(tmpName, ptSubPaths);
    path.select();
    var d = new ActionDescriptor();
    var r = new ActionReference();
    r.putClass(psT("contentLayer"));
    d.putReference(psC("null"), r);
    var d2 = new ActionDescriptor();
    var d3 = new ActionDescriptor();
    d3.putObject(psC("Clr "), psC("RGBC"), psRgbDesc(fillHex || "#FFFFFF"));
    d2.putObject(psC("Type"), psT("solidColorLayer"), d3);
    d.putObject(psC("Usng"), psT("contentLayer"), d2);
    executeAction(psC("Mk  "), d, DialogModes.NO);
    var l = doc.activeLayer;
    l.name = name;
    try { path.remove(); } catch (e) {}
    if (fillOpacity !== undefined && fillOpacity !== null) {
        l.fillOpacity = Number(fillOpacity);
    }
    if (strokeSpec) {
        psApplyLayerStyle(doc, l, { stroke: strokeSpec });
    }
    return psAdoptLayer(l, targetGroup);
}

// ---- Layer styles (ActionManager Lefx: FrFX, DrSh, SoFi) ----
function psApplyLayerStyle(doc, layer, opts) {
    doc.activeLayer = layer;
    var d = new ActionDescriptor();
    var r = new ActionReference();
    r.putProperty(psC("Prpr"), psC("Lefx"));
    r.putEnumerated(psC("Lyr "), psC("Ordn"), psC("Trgt"));
    d.putReference(psC("null"), r);

    var e = new ActionDescriptor();
    e.putUnitDouble(psC("Scl "), psC("#Prc"), 100);

    if (opts.stroke) {
        var st = opts.stroke;
        var posMap = { "center": "CtrF", "inside": "InsF", "outside": "OutF", "CtrF": "CtrF", "InsF": "InsF", "OutF": "OutF" };
        var posCode = posMap[st.position || st.pos || "center"] || "CtrF";
        var s = new ActionDescriptor();
        s.putBoolean(psC("enab"), true);
        s.putBoolean(psT("present"), true);
        s.putBoolean(psT("showInDialog"), true);
        s.putEnumerated(psC("Styl"), psC("FStl"), psC(posCode));
        s.putEnumerated(psC("PntT"), psC("FrFl"), psC("SClr"));
        s.putEnumerated(psC("Md  "), psC("BlnM"), psC(psBlendModeCharID(st.blend_mode || "NORMAL")));
        s.putUnitDouble(psC("Opct"), psC("#Prc"), (st.opacity !== undefined && st.opacity !== null) ? Number(st.opacity) : 100);
        s.putUnitDouble(psC("Sz  "), psC("#Pxl"), Number(st.px || st.size || 2));
        s.putObject(psC("Clr "), psC("RGBC"), psRgbDesc(st.hex || "#000000"));
        e.putObject(psC("FrFX"), psC("FrFX"), s);
    }

    if (opts.shadow) {
        var sh = opts.shadow;
        var h = new ActionDescriptor();
        h.putBoolean(psC("enab"), true);
        h.putBoolean(psT("present"), true);
        h.putBoolean(psT("showInDialog"), true);
        h.putEnumerated(psC("Md  "), psC("BlnM"), psC(psBlendModeCharID(sh.blend_mode || "MULTIPLY")));
        h.putObject(psC("Clr "), psC("RGBC"), psRgbDesc(sh.hex || "#000000"));
        h.putUnitDouble(psC("Opct"), psC("#Prc"), (sh.opacity !== undefined && sh.opacity !== null) ? Number(sh.opacity) : 65);
        h.putBoolean(psC("uglg"), false);
        h.putUnitDouble(psC("lagl"), psC("#Ang"), (sh.angle !== undefined && sh.angle !== null) ? Number(sh.angle) : 135);
        h.putUnitDouble(psC("Dstn"), psC("#Pxl"), (sh.distance !== undefined && sh.distance !== null) ? Number(sh.distance) : 8);
        h.putUnitDouble(psC("Ckmt"), psC("#Pxl"), (sh.spread !== undefined && sh.spread !== null) ? Number(sh.spread) : 0);
        h.putUnitDouble(psC("blur"), psC("#Pxl"), (sh.size !== undefined && sh.size !== null) ? Number(sh.size) : 16);
        h.putUnitDouble(psC("Nose"), psC("#Prc"), 0);
        h.putBoolean(psC("AntA"), true);
        e.putObject(psC("DrSh"), psC("DrSh"), h);
    }

    if (opts.color_overlay) {
        var co = opts.color_overlay;
        var c = new ActionDescriptor();
        c.putBoolean(psC("enab"), true);
        c.putBoolean(psT("present"), true);
        c.putBoolean(psT("showInDialog"), true);
        c.putEnumerated(psC("Md  "), psC("BlnM"), psC(psBlendModeCharID(co.blend_mode || "NORMAL")));
        c.putObject(psC("Clr "), psC("RGBC"), psRgbDesc(co.hex || "#FFFFFF"));
        c.putUnitDouble(psC("Opct"), psC("#Prc"), (co.opacity !== undefined && co.opacity !== null) ? Number(co.opacity) : 100);
        e.putObject(psC("SoFi"), psC("SoFi"), c);
    }

    d.putObject(psC("T   "), psC("Lefx"), e);
    executeAction(psC("setd"), d, DialogModes.NO);
    return layer;
}

// ---- Smart Objects & Image Placement ----
function psCreatePlaceholderSO(doc, name, x0, y0, x1, y1, hex, clipToBelow, targetGroup) {
    var boxW = Math.max(10, Math.round(x1 - x0));
    var boxH = Math.max(10, Math.round(y1 - y0));
    var maxBase = 640;
    var scaleDown = Math.max(1.0, Math.max(boxW, boxH) / maxBase);
    var baseW = Math.max(16, Math.round(boxW / scaleDown));
    var baseH = Math.max(16, Math.round(boxH / scaleDown));

    var l = doc.artLayers.add();
    l.name = name;
    doc.activeLayer = l;
    doc.selection.select(psRectPts(0, 0, baseW, baseH));
    doc.selection.fill(psRgb(hex || "#2A3240"));
    doc.selection.deselect();
    executeAction(psT("newPlacedLayer"), undefined, DialogModes.NO);
    var so = doc.activeLayer;
    so.name = name;
    if (Math.abs(boxW - baseW) > 1 || Math.abs(boxH - baseH) > 1) {
        so.resize((boxW / baseW) * 100.0, (boxH / baseH) * 100.0, AnchorPosition.TOPLEFT);
    }
    var b = psLayerBoundsPx(so);
    so.translate(new UnitValue(x0 - b[0], "px"), new UnitValue(y0 - b[1], "px"));
    psAdoptLayer(so, targetGroup);
    if (clipToBelow) {
        try { so.grouped = true; } catch (e) {}
    }
    return so;
}

function psPlaceImageSO(doc, filePath, name, boxX, boxY, boxW, boxH, fitMode, targetGroup) {
    var f = new File(filePath);
    if (!f.exists) throw new Error("Image file not found: " + filePath);
    var d = new ActionDescriptor();
    d.putPath(psC("null"), f);
    d.putEnumerated(psC("FTcs"), psC("QCSt"), psC("Qcsa"));
    executeAction(psC("Plc "), d, DialogModes.NO);
    var l = doc.activeLayer;
    if (name) l.name = name;

    if (boxW > 0 && boxH > 0) {
        var b = psLayerBoundsPx(l);
        var curW = b[2] - b[0];
        var curH = b[3] - b[1];
        if (curW > 0 && curH > 0) {
            var mode = String(fitMode || "contain").toLowerCase();
            var sx = 100.0;
            var sy = 100.0;
            if (mode === "contain") {
                var r = Math.min(boxW / curW, boxH / curH) * 100.0;
                sx = r; sy = r;
            } else if (mode === "cover") {
                var r2 = Math.max(boxW / curW, boxH / curH) * 100.0;
                sx = r2; sy = r2;
            } else if (mode === "stretch") {
                sx = (boxW / curW) * 100.0;
                sy = (boxH / curH) * 100.0;
            }
            if (mode !== "none" && (Math.abs(sx - 100) > 0.05 || Math.abs(sy - 100) > 0.05)) {
                l.resize(sx, sy, AnchorPosition.MIDDLECENTER);
            }
            var b2 = psLayerBoundsPx(l);
            var curCx = (b2[0] + b2[2]) / 2.0;
            var curCy = (b2[1] + b2[3]) / 2.0;
            var tgtCx = boxX + boxW / 2.0;
            var tgtCy = boxY + boxH / 2.0;
            l.translate(new UnitValue(tgtCx - curCx, "px"), new UnitValue(tgtCy - curCy, "px"));
        }
    }
    return psAdoptLayer(l, targetGroup);
}

function psReplaceSmartObject(doc, layer, filePath) {
    var f = new File(filePath);
    if (!f.exists) throw new Error("Replacement file not found: " + filePath);
    if (layer.typename !== "ArtLayer" || layer.kind !== LayerKind.SMARTOBJECT) {
        throw new Error("Target layer is not a Smart Object: " + layer.name);
    }
    doc.activeLayer = layer;
    var d = new ActionDescriptor();
    d.putPath(psC("null"), f);
    executeAction(psT("placedLayerReplaceContents"), d, DialogModes.NO);
    return doc.activeLayer;
}

// ---- Font lookup & Text layer ----
function psResolveFont(requested) {
    var req = psTrim(requested || "NotoSansSC-Bold");
    var reqLower = req.toLowerCase();
    var fallback = null;
    for (var i = 0; i < app.fonts.length; i++) {
        var f = app.fonts[i];
        if (f.postScriptName === req) return { font: f.postScriptName, exact: true };
        if (!fallback && (f.postScriptName.toLowerCase() === reqLower || f.name.toLowerCase() === reqLower)) {
            fallback = f.postScriptName;
        }
    }
    if (fallback) return { font: fallback, exact: false };
    // Second pass: safe CJK/Latin defaults
    var defaults = ["NotoSansSC-Bold", "NotoSansSC-Regular", "MicrosoftYaHei-Bold", "MicrosoftYaHei", "Bahnschrift-Bold", "ArialMT"];
    for (var j = 0; j < defaults.length; j++) {
        for (var k = 0; k < app.fonts.length; k++) {
            if (app.fonts[k].postScriptName === defaults[j]) {
                return { font: defaults[j], exact: false, fallback_from: req };
            }
        }
    }
    return { font: app.fonts.length > 0 ? app.fonts[0].postScriptName : req, exact: false, fallback_from: req };
}

function psParseJustification(just) {
    var k = String(just || "LEFT").toUpperCase();
    if (k === "CENTER") return Justification.CENTER;
    if (k === "RIGHT") return Justification.RIGHT;
    if (k === "LEFTJUSTIFIED") return Justification.LEFTJUSTIFIED;
    if (k === "CENTERJUSTIFIED") return Justification.CENTERJUSTIFIED;
    if (k === "RIGHTJUSTIFIED") return Justification.RIGHTJUSTIFIED;
    if (k === "FULLYJUSTIFIED") return Justification.FULLYJUSTIFIED;
    return Justification.LEFT;
}

function psAddTextLayer(doc, opts) {
    var content = "";
    if (opts.text_file) {
        content = psReadUtf8(opts.text_file);
    } else if (opts.text !== undefined && opts.text !== null) {
        content = String(opts.text);
    }
    content = content.replace(/\r\n/g, "\r").replace(/\n/g, "\r");

    var l = doc.artLayers.add();
    l.kind = LayerKind.TEXT;
    l.name = opts.name || "Text";
    var t = l.textItem;

    var isPara = (opts.box_width && Number(opts.box_width) > 0);
    t.kind = isPara ? TextType.PARAGRAPHTEXT : TextType.POINTTEXT;

    var fontRes = psResolveFont(opts.font || "NotoSansSC-Bold");
    t.font = fontRes.font;
    var sizePx = Number(opts.size_px || 48);
    t.size = psPX(doc, sizePx);
    t.color = psRgb(opts.color_hex || "#FFFFFF");
    t.justification = psParseJustification(opts.justification || "LEFT");

    if (opts.leading_px && Number(opts.leading_px) > 0) {
        t.useAutoLeading = false;
        t.leading = psPX(doc, Number(opts.leading_px));
    }
    if (opts.tracking !== undefined && opts.tracking !== null) {
        t.tracking = Number(opts.tracking);
    }
    if (opts.space_after_px && Number(opts.space_after_px) > 0) {
        t.spaceAfter = psPX(doc, Number(opts.space_after_px));
    }

    var x = Number(opts.x || 0);
    var y = Number(opts.y || 0);
    if (isPara) {
        t.width = psPX(doc, Number(opts.box_width));
        t.height = psPX(doc, Number(opts.box_height || (sizePx * 3)));
        t.position = [new UnitValue(x, "px"), new UnitValue(y, "px")];
    } else {
        var baselineY = opts.y_is_baseline ? y : (y + Math.round(sizePx * 0.86));
        t.position = [new UnitValue(x, "px"), new UnitValue(baselineY, "px")];
    }

    t.contents = content;

    if (opts.target_group) {
        var grp = psEnsureGroup(doc, opts.target_group);
        psAdoptLayer(l, grp);
    }
    return { layer: l, font_resolved: fontRes };
}

// ---- Swatch loading (.aco) ----
function psLoadSwatches(acoPath, replaceExisting) {
    var f = new File(acoPath);
    if (!f.exists) throw new Error("Swatch file (.aco) not found: " + acoPath);
    var d = new ActionDescriptor();
    var r = new ActionReference();
    r.putProperty(psC("Prpr"), psC("Clrs"));
    r.putEnumerated(psC("capp"), psC("Ordn"), psC("Trgt"));
    d.putReference(psC("null"), r);
    d.putPath(psC("T   "), f);
    if (replaceExisting) {
        executeAction(psC("setd"), d, DialogModes.NO);
    } else {
        d.putBoolean(psT("append"), true);
        executeAction(psC("setd"), d, DialogModes.NO);
    }
    return f.fsName;
}

// ---- Save & Export ----
function psEnsureParentFolder(filePath) {
    var f = new File(filePath);
    var folder = f.parent;
    if (folder && !folder.exists) {
        folder.create();
    }
    return f;
}

function psSavePsd(doc, outputPath) {
    var f = psEnsureParentFolder(outputPath);
    var opt = new PhotoshopSaveOptions();
    opt.alphaChannels = true;
    opt.annotations = true;
    opt.embedColorProfile = true;
    opt.layers = true;
    opt.spotColors = true;
    doc.saveAs(f, opt, false, Extension.LOWERCASE);
    return f.fsName;
}

function psExportImage(doc, outputPath, fmt, quality, hideGuides) {
    var f = psEnsureParentFolder(outputPath);
    var format = String(fmt || "PNG").toUpperCase();
    var guidesLayer = null;
    var guidesWasVisible = false;

    if (hideGuides) {
        guidesLayer = psFindLayer(doc, "_GUIDES") || psFindLayer(doc, "_GUIDE");
        if (guidesLayer) {
            guidesWasVisible = guidesLayer.visible;
            guidesLayer.visible = false;
        }
    }

    var tempDoc = null;
    var exportDoc = doc;
    try {
        // PNG does not support CMYK in Photoshop: duplicate & convert to RGB for PNG export
        if (format === "PNG" && doc.mode === DocumentMode.CMYK) {
            tempDoc = doc.duplicate("tmp_rgb_export", false);
            tempDoc.changeMode(ChangeMode.RGB);
            exportDoc = tempDoc;
        }

        if (format === "PNG") {
            var pngOpt = new PNGSaveOptions();
            pngOpt.compression = 6;
            pngOpt.interlaced = false;
            exportDoc.saveAs(f, pngOpt, true, Extension.LOWERCASE);
        } else if (format === "JPG" || format === "JPEG") {
            var jpgOpt = new JPEGSaveOptions();
            jpgOpt.quality = Math.max(1, Math.min(12, parseInt(quality, 10) || 10));
            jpgOpt.embedColorProfile = true;
            jpgOpt.formatOptions = FormatOptions.STANDARDBASELINE;
            exportDoc.saveAs(f, jpgOpt, true, Extension.LOWERCASE);
        } else if (format === "TIFF" || format === "TIF") {
            var tifOpt = new TiffSaveOptions();
            tifOpt.imageCompression = TIFFEncoding.TIFFLZW;
            tifOpt.layers = true;
            tifOpt.embedColorProfile = true;
            exportDoc.saveAs(f, tifOpt, true, Extension.LOWERCASE);
        } else if (format === "PDF") {
            var pdfOpt = new PDFSaveOptions();
            pdfOpt.preserveEditing = false;
            pdfOpt.embedColorProfile = true;
            exportDoc.saveAs(f, pdfOpt, true, Extension.LOWERCASE);
        } else {
            throw new Error("Unsupported export format: " + fmt);
        }
    } finally {
        if (tempDoc) {
            try { tempDoc.close(SaveOptions.DONOTSAVECHANGES); } catch (e) {}
            app.activeDocument = doc;
        }
        if (guidesLayer) {
            try { guidesLayer.visible = guidesWasVisible; } catch (e2) {}
        }
    }
    return f.fsName;
}

// ---- QA Bounds Audit ----
function psQaAudit(doc, safeMarginPx, tolerancePx) {
    var w = doc.width.as("px");
    var h = doc.height.as("px");
    var dpi = doc.resolution;
    var margin = Number(safeMarginPx || 0);
    var tol = (tolerancePx !== undefined && tolerancePx !== null) ? Number(tolerancePx) : 4;
    var offenders = [];
    var checked = [];

    function shouldSkipGroup(name) {
        var u = String(name).toUpperCase();
        return (u === "_GUIDES" || u === "_GUIDE" || u === "BG" || u === "BACKGROUND" || u === "CUTLINE" || u === "WHITE_INK");
    }

    function walk(container, prefix) {
        for (var i = 0; i < container.layers.length; i++) {
            var l = container.layers[i];
            if (!l.visible) continue;
            var p = prefix ? (prefix + "/" + l.name) : l.name;
            if (l.typename === "LayerSet") {
                if (shouldSkipGroup(l.name)) continue;
                walk(l, p);
            } else {
                var kind = psLayerKindStr(l);
                if (kind === "TEXT" || kind === "SMART_OBJECT") {
                    var b = psLayerBoundsPx(l);
                    // Ignore empty layers
                    if (b[2] - b[0] <= 0 && b[3] - b[1] <= 0) continue;
                    var item = { path: p, kind: kind, bounds: b };
                    checked.push(item);
                    if (margin > 0) {
                        var issues = [];
                        if (b[0] < margin - tol) issues.push("left<" + margin + " (" + b[0] + ")");
                        if (b[1] < margin - tol) issues.push("top<" + margin + " (" + b[1] + ")");
                        if (b[2] > w - margin + tol) issues.push("right>" + (w - margin) + " (" + b[2] + ")");
                        if (b[3] > h - margin + tol) issues.push("bottom>" + (h - margin) + " (" + b[3] + ")");
                        if (issues.length > 0) {
                            offenders.push({ path: p, kind: kind, bounds: b, issues: issues });
                        }
                    }
                }
            }
        }
    }

    walk(doc, "");

    return {
        document: doc.name,
        width_px: w,
        height_px: h,
        width_mm: psPxToMm(w, dpi),
        height_mm: psPxToMm(h, dpi),
        dpi: dpi,
        dpi_ok: dpi >= 300,
        color_mode: psDocModeStr(doc),
        safe_margin_px: margin,
        tolerance_px: tol,
        checked_layers_count: checked.length,
        offenders_count: offenders.length,
        offenders: offenders,
        pass: (dpi >= 300 && offenders.length === 0)
    };
}
