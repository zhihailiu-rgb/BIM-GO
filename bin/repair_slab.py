"""Repair faces the conversion engine dropped, using a Revit FBX export.

The DDC engine refuses some large planar components (a floor slab with many
holes, for example): it keeps the 5 cm rim but drops the two big faces, so the
element is present yet invisible. Revit's own FBX export has the correct
tessellation, and its coordinates sit in exactly the same local space as the
GLB (feet, Z-up), so the mesh can be swapped in directly.

Public API:  repair(glb_path, fbx_path, ...) -> list of repairs
CLI:         python repair_slab.py <in.glb> <model.fbx> [out.glb]
"""

# 作者：刘志海 · lzh11233@163.com
import json
import math
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import fbx_reader  # noqa: E402

CT = {5126: ("f", 4), 5125: ("I", 4), 5123: ("H", 2), 5121: ("B", 1)}
NC = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


# ----------------------------------------------------------------- GLB in/out
def load_glb(path):
    data = open(path, "rb").read()
    if data[:4] != b"glTF":
        raise ValueError("not a GLB file")
    jlen = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20:20 + jlen].decode("utf-8"))
    blen = struct.unpack_from("<I", data, 20 + jlen)[0]
    bindata = data[28 + jlen:28 + jlen + blen]
    return doc, bindata


def save_glb(path, doc, bindata):
    js = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    js += b" " * ((-len(js)) % 4)
    bin_ = bindata + b"\x00" * ((-len(bindata)) % 4)
    out = bytearray(b"glTF")
    out += struct.pack("<II", 2, 12 + 8 + len(js) + 8 + len(bin_))
    out += struct.pack("<II", len(js), 0x4E4F534A) + js
    out += struct.pack("<II", len(bin_), 0x004E4942) + bin_
    open(path, "wb").write(out)


def accessor_values(doc, bindata, idx):
    a = doc["accessors"][idx]
    bv = doc["bufferViews"][a["bufferView"]]
    fmt, size = CT[a["componentType"]]
    n = NC[a["type"]]
    stride = bv.get("byteStride") or size * n
    base = bv.get("byteOffset", 0) + a.get("byteOffset", 0)
    return [struct.unpack_from("<" + fmt * n, bindata, base + k * stride) for k in range(a["count"])]


def mesh_stats(doc, bindata, mesh_index):
    """Surface area and XY extent of a mesh in its own local space."""
    area = 0.0
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    for pr in doc["meshes"][mesh_index]["primitives"]:
        if "POSITION" not in pr["attributes"]:
            continue
        pts = accessor_values(doc, bindata, pr["attributes"]["POSITION"])
        for (x, y, z) in pts:
            lo[0], lo[1], lo[2] = min(lo[0], x), min(lo[1], y), min(lo[2], z)
            hi[0], hi[1], hi[2] = max(hi[0], x), max(hi[1], y), max(hi[2], z)
        if "indices" in pr:
            seq = [v[0] for v in accessor_values(doc, bindata, pr["indices"])]
            tri = [(seq[i], seq[i + 1], seq[i + 2]) for i in range(0, len(seq) - 2, 3)]
        else:
            tri = [(i, i + 1, i + 2) for i in range(0, len(pts) - 2, 3)]
        for a, b, c in tri:
            ax, ay, az = pts[a]
            bx, by, bz = pts[b]
            cx, cy, cz = pts[c]
            ux, uy, uz = bx - ax, by - ay, bz - az
            vx, vy, vz = cx - ax, cy - ay, cz - az
            nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
            area += 0.5 * math.sqrt(nx * nx + ny * ny + nz * nz)
    return area, lo, hi


# ---------------------------------------------------------------------- FBX
def fbx_meshes(path):
    """element id -> (vertices flat list [x,y,z,...], triangles [(i,j,k),...])"""
    doc = fbx_reader.parse(path)
    models, geoms, links = fbx_reader.objects_and_links(doc)
    children = {}
    for child_id, parent_id in links.items():
        if child_id in geoms:
            children.setdefault(parent_id, []).append(child_id)

    pat = re.compile(r"\[(\d+)\]")
    out = {}
    for mid, m in models.items():
        hit = pat.findall(m["name"])
        if not hit:
            continue
        eid = hit[-1]
        verts, tris = [], []
        for gid in children.get(mid, []):
            g = geoms[gid]
            v = fbx_reader.child_array(g, "Vertices") or []
            pvi = fbx_reader.child_array(g, "PolygonVertexIndex") or []
            if not v or not pvi:
                continue
            base = len(verts) // 3
            verts.extend(v)
            poly = []
            for k in pvi:
                if k < 0:
                    poly.append((~k) + base)
                    for t in range(1, len(poly) - 1):
                        tris.append((poly[0], poly[t], poly[t + 1]))
                    poly = []
                else:
                    poly.append(k + base)
            if len(poly) > 2:
                for t in range(1, len(poly) - 1):
                    tris.append((poly[0], poly[t], poly[t + 1]))
        if tris:
            out[eid] = (verts, tris)
    return out


def tri_area(verts, tris):
    area = 0.0
    for a, b, c in tris:
        ax, ay, az = verts[a * 3:a * 3 + 3]
        bx, by, bz = verts[b * 3:b * 3 + 3]
        cx, cy, cz = verts[c * 3:c * 3 + 3]
        ux, uy, uz = bx - ax, by - ay, bz - az
        vx, vy, vz = cx - ax, cy - ay, cz - az
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        area += 0.5 * math.sqrt(nx * nx + ny * ny + nz * nz)
    return area


# ------------------------------------------------------------------- repair
def repair(glb_path, fbx_path, out_path=None, bbox_min=1000.0, ratio=0.05, growth=10.0):
    """Swap dropped large planar faces for the FBX tessellation.

    bbox_min: minimum plan area (local units^2) for an element to be considered
    ratio:    mesh area / bbox area below which an element looks "holed out"
    growth:   the FBX mesh must be at least this many times bigger to be used
    """
    out_path = out_path or glb_path
    doc, bindata = load_glb(glb_path)
    fbx = fbx_meshes(fbx_path)

    extra = bytearray(b"\x00" * ((-len(bindata)) % 4))
    n_bv = len(doc["bufferViews"])
    n_acc = len(doc["accessors"])
    patched = []

    for node in doc["nodes"]:
        mi = node.get("mesh")
        name = node.get("name", "")
        if mi is None or not name.startswith("element_"):
            continue
        eid = name.split("_", 1)[1]
        area, lo, hi = mesh_stats(doc, bindata, mi)
        bbox_area = (hi[0] - lo[0]) * (hi[1] - lo[1])
        if bbox_area < bbox_min or area <= 0:
            continue
        if area / bbox_area >= ratio:
            continue
        if eid not in fbx:
            continue
        verts, tris = fbx[eid]
        fbx_area = tri_area(verts, tris)
        if fbx_area < area * growth:
            continue

        pos = struct.pack("<%df" % len(verts), *verts)
        idx = struct.pack("<%dI" % (len(tris) * 3), *[i for t in tris for i in t])
        off_pos = len(bindata) + len(extra)
        extra += pos
        pad = (-(off_pos + len(pos))) % 4
        extra += b"\x00" * pad
        off_idx = off_pos + len(pos) + pad
        extra += idx

        doc["bufferViews"].append({"buffer": 0, "byteOffset": off_pos, "byteLength": len(pos), "target": 34962})
        doc["bufferViews"].append({"buffer": 0, "byteOffset": off_idx, "byteLength": len(idx), "target": 34963})
        xs, ys, zs = verts[0::3], verts[1::3], verts[2::3]
        doc["accessors"].append({"bufferView": n_bv, "componentType": 5126, "count": len(verts) // 3,
                                 "type": "VEC3", "min": [min(xs), min(ys), min(zs)],
                                 "max": [max(xs), max(ys), max(zs)]})
        doc["accessors"].append({"bufferView": n_bv + 1, "componentType": 5125,
                                 "count": len(tris) * 3, "type": "SCALAR"})
        n_bv += 2
        n_acc += 2

        material = None
        if doc["meshes"][mi]["primitives"]:
            material = doc["meshes"][mi]["primitives"][0].get("material")
        prim = {"attributes": {"POSITION": n_acc - 2}, "indices": n_acc - 1, "mode": 4}
        if material is not None:
            prim["material"] = material
        doc["meshes"][mi]["primitives"] = [prim]

        patched.append({"element": eid, "before": round(area, 1), "after": round(fbx_area, 1),
                        "triangles": len(tris)})

        bindata = bindata  # unchanged; new data lives in `extra`

    if not patched:
        return []

    new_bin = bindata + bytes(extra)
    doc["buffers"][0]["byteLength"] = len(new_bin)
    save_glb(out_path, doc, new_bin)
    return patched


if __name__ == "__main__":
    src, fbx = sys.argv[1], sys.argv[2]
    dst = sys.argv[3] if len(sys.argv) > 3 else src
    res = repair(src, fbx, dst)
    print(json.dumps(res, ensure_ascii=False, indent=2))
