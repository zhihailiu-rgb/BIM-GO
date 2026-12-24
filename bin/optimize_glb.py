"""GLB 几何减面（纯 Python 标准库，离线可用）。

数字孪生 WEB3D 场景：机电管线/风管三角面占比高，但视觉上只需要轮廓，
按构件类别做顶点聚类减面，在保留颜色、材质、属性(extras)的前提下
大幅压缩三角面数。

用法:
    from optimize_glb import optimize
    stats = optimize("model.glb", preset="balanced", categories={element_id: Category})

预设:
    preserve    不减面（仅统计）
    balanced    机电适中减面，结构轻度减面（推荐）
    aggressive  机电强减面，结构中度减面（大场景/SaaS 预览）
    ultra       极限减面（移动端，轮廓优先）
"""

# 作者：刘志海 · lzh11233@163.com
import json
import math
import os
import struct
import sys

COMPONENT = {5120: "b", 5121: "B", 5122: "h", 5123: "H", 5125: "I", 5126: "f"}
TYPE_SIZE = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}

# 机电类构件：允许更强减面
MEP_CATEGORIES = {
    "Pipes", "Pipe Fittings", "Ducts", "Duct Fittings", "Duct Accessories",
    "Cable Trays", "Cable Tray Fittings", "Conduits", "Conduit Fittings",
    "Mechanical Equipment", "Plumbing Fixtures", "Sprinklers", "Fire Alarm Devices",
    "Electrical Equipment", "Lighting Fixtures", "Air Terminals", "Valves", "Fittings",
}
# 中文类别名也识别（元素表 Category 通常是英文，这里兼容）
MEP_CATEGORIES_CN = {
    "管道", "管件", "风管", "风管管件", "风管附件", "电缆桥架", "桥架配件",
    "线管", "机械设备", "卫生器具", "喷淋装置", "电气设备", "照明设备",
}

# 顶点聚类网格尺寸（单位：米）。值越大减面越狠；固定值便于按管径/构件尺度理解。
# balanced 的机电 25 mm：50 mm 管径圆周约 6~10 段，数字孪生足够。
PRESETS = {
    "preserve": {"mep": 0.0, "struct": 0.0, "other": 0.0},
    "balanced": {"mep": 0.025, "struct": 0.008, "other": 0.025},
    "aggressive": {"mep": 0.050, "struct": 0.015, "other": 0.050},
    "ultra": {"mep": 0.100, "struct": 0.030, "other": 0.100},
}

# 结构类：以保形为主，减面力度最低
STRUCT_CATEGORIES = {
    "Walls", "Columns", "Floors", "Ceilings", "Roofs", "Doors", "Windows",
    "Curtain Panels", "Curtain Wall Mullions", "Stairs", "Ramps", "Railings",
    "Structural Framing", "Structural Foundations", "Site", "Parking",
    "墙", "柱", "楼板", "天花板", "屋顶", "门", "窗", "楼梯", "坡道", "栏杆",
}


def parse_glb(path):
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:4] != b"glTF":
        raise ValueError("不是有效的 GLB 文件")
    version, declared = struct.unpack("<II", data[4:12])
    chunks, off = [], 12
    while off + 8 <= len(data):
        length, ctype = struct.unpack("<II", data[off:off + 8])
        chunks.append([ctype, data[off + 8:off + 8 + length]])
        off += 8 + length
    doc = binchunk = None
    for ctype, payload in chunks:
        if ctype == 0x4E4F534A and doc is None:
            doc = json.loads(payload.decode("utf-8").rstrip(" \x00"))
        elif ctype == 0x004E4942 and binchunk is None:
            binchunk = bytearray(payload)
    if doc is None or binchunk is None:
        raise ValueError("GLB 缺少 JSON 或 BIN chunk")
    return doc, binchunk


def accessor_meta(doc, ai):
    acc = doc["accessors"][ai]
    view = doc["bufferViews"][acc["bufferView"]]
    comp = COMPONENT[acc["componentType"]]
    n = TYPE_SIZE[acc["type"]]
    stride = view.get("byteStride") or struct.calcsize(comp) * n
    base = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
    return acc, view, comp, n, stride, base


def read_positions(doc, binchunk, ai):
    acc, view, comp, n, stride, base = accessor_meta(doc, ai)
    if comp != "f" or n != 3:
        return None
    unpack = struct.Struct("<fff").unpack_from
    return [unpack(binchunk, base + i * stride) for i in range(acc["count"])]


def read_indices(doc, binchunk, ai):
    acc, view, comp, n, stride, base = accessor_meta(doc, ai)
    if n != 1 or comp not in ("B", "H", "I"):
        return None
    fmt = "<" + comp
    size = struct.calcsize(fmt)
    if stride == size:
        flat = struct.unpack("<%d%s" % (acc["count"], comp),
                             bytes(binchunk[base:base + acc["count"] * size]))
        return list(flat)
    one = struct.Struct(fmt).unpack_from
    return [one(binchunk, base + i * stride)[0] for i in range(acc["count"])]


def append_accessor(doc, binchunk, values, component_type, attr_type, target):
    comp = COMPONENT[component_type]
    n = TYPE_SIZE[attr_type]
    fmt = "<" + comp * n
    pack = struct.Struct(fmt).pack
    blob = bytearray()
    for i in range(0, len(values), n):
        blob += pack(*values[i:i + n])
    while len(blob) % 4:
        blob.append(0)
    offset = len(binchunk)
    binchunk.extend(blob)
    view_i = len(doc["bufferViews"])
    doc["bufferViews"].append({
        "buffer": 0, "byteOffset": offset, "byteLength": len(blob), "target": target,
    })
    acc_i = len(doc["accessors"])
    doc["accessors"].append({
        "bufferView": view_i, "componentType": component_type,
        "count": len(values) // n, "type": attr_type,
    })
    return acc_i


def cluster_simplify(positions, indices, voxel):
    """顶点聚类：空间网格内顶点合并，重建三角形并去重。"""
    if voxel <= 0 or len(positions) < 3:
        return positions, indices, len(positions), len(indices) // 3

    mapping = {}
    new_positions = []
    remap = [0] * len(positions)
    inv = 1.0 / voxel
    for i, (x, y, z) in enumerate(positions):
        key = (int(math.floor(x * inv)), int(math.floor(y * inv)), int(math.floor(z * inv)))
        ni = mapping.get(key)
        if ni is None:
            ni = len(new_positions)
            mapping[key] = ni
            new_positions.append((x, y, z))
        remap[i] = ni

    if indices is None:
        indices = list(range(len(positions)))
    new_indices = []
    seen = set()
    add = new_indices.extend
    for i in range(0, len(indices) - 2, 3):
        a, b, c = remap[indices[i]], remap[indices[i + 1]], remap[indices[i + 2]]
        if a == b or b == c or a == c:
            continue
        tri = (a, b, c)
        if tri in seen:
            continue
        seen.add(tri)
        add(tri)
    return new_positions, new_indices, len(positions), len(indices) // 3


def prune_accessors(doc):
    """删除不再被引用的 accessor（减面替换后留下的旧顶点/索引数据）。"""
    used = set()
    for mesh in doc.get("meshes", []):
        for prim in mesh.get("primitives", []):
            for ai in prim.get("attributes", {}).values():
                used.add(ai)
            if "indices" in prim:
                used.add(prim["indices"])
            for target in prim.get("targets", []):
                for ai in target.values():
                    used.add(ai)
    for skin in doc.get("skins", []):
        if "inverseBindMatrices" in skin:
            used.add(skin["inverseBindMatrices"])
    for anim in doc.get("animations", []):
        for sampler in anim.get("samplers", []):
            used.add(sampler["input"])
            used.add(sampler["output"])

    ordered = sorted(i for i in used if i < len(doc["accessors"]))
    old_to_new = {old: i for i, old in enumerate(ordered)}
    doc["accessors"] = [doc["accessors"][i] for i in ordered]

    for mesh in doc.get("meshes", []):
        for prim in mesh.get("primitives", []):
            prim["attributes"] = {k: old_to_new[v] for k, v in prim["attributes"].items()}
            if "indices" in prim:
                prim["indices"] = old_to_new[prim["indices"]]
            prim["targets"] = [{k: old_to_new[v] for k, v in t.items()}
                               for t in prim.get("targets", [])]
    for skin in doc.get("skins", []):
        if "inverseBindMatrices" in skin:
            skin["inverseBindMatrices"] = old_to_new[skin["inverseBindMatrices"]]
    for anim in doc.get("animations", []):
        for sampler in anim.get("samplers", []):
            sampler["input"] = old_to_new[sampler["input"]]
            sampler["output"] = old_to_new[sampler["output"]]
    return doc


def compact_bin(doc, binchunk):
    """重建 BIN：丢弃被替换的旧 accessor 数据，真正缩小文件。"""
    used = {acc["bufferView"] for acc in doc["accessors"]}
    for img in doc.get("images", []):
        if "bufferView" in img:
            used.add(img["bufferView"])
    ordered = sorted(used)
    old_to_new = {old: i for i, old in enumerate(ordered)}
    newbin = bytearray()
    newviews = []
    for old in ordered:
        view = dict(doc["bufferViews"][old])
        offset = view.get("byteOffset", 0)
        length = view["byteLength"]
        while len(newbin) % 4:
            newbin.append(0)
        view["byteOffset"] = len(newbin)
        newbin.extend(binchunk[offset:offset + length])
        newviews.append(view)
    doc["bufferViews"] = newviews
    for acc in doc["accessors"]:
        acc["bufferView"] = old_to_new[acc["bufferView"]]
    for img in doc.get("images", []):
        if "bufferView" in img:
            img["bufferView"] = old_to_new[img["bufferView"]]
    if doc.get("buffers"):
        doc["buffers"][0]["byteLength"] = len(newbin)
    return doc, newbin


def optimize(path, preset="balanced", categories=None, compress_only_mep=False):
    """原地优化 GLB；返回统计字典。失败时抛出，调用方负责回退。"""
    if preset not in PRESETS:
        raise ValueError("未知预设: " + preset)
    doc, binchunk = parse_glb(path)
    size_before = os.path.getsize(path)
    categories = categories or {}
    scales = PRESETS[preset]

    stats = {
        "preset": preset,
        "nodes_total": len(doc.get("nodes", [])),
        "nodes_simplified": 0, "triangles_before": 0, "triangles_after": 0,
        "vertices_before": 0, "vertices_after": 0, "by_category": {},
    }

    # v3.28.2：引擎会对相同实例共享 mesh，按 mesh 去重只简化一次，
    # 避免重复简化同一几何、也避免统计把共享几何按节点重复累加。
    processed_meshes = set()
    for node in doc.get("nodes", []):
        if "mesh" not in node or node["mesh"] in processed_meshes:
            continue
        processed_meshes.add(node["mesh"])
        eid = str((node.get("extras") or {}).get("element_id") or "")
        category = categories.get(eid, "")
        is_mep = category in MEP_CATEGORIES or category in MEP_CATEGORIES_CN
        is_struct = category in STRUCT_CATEGORIES
        if compress_only_mep and not is_mep:
            voxel = 0.0
        else:
            voxel = (scales["mep"] if is_mep else
                     scales["struct"] if is_struct else
                     scales["other"] if category else scales["struct"])
        mesh = doc["meshes"][node["mesh"]]
        node_before = node_after = 0
        for prim in mesh.get("primitives", []):
            ai = prim.get("attributes", {}).get("POSITION")
            if ai is None:
                continue
            pts = read_positions(doc, binchunk, ai)
            if not pts:
                continue
            idx_ai = prim.get("indices")
            idx = read_indices(doc, binchunk, idx_ai) if idx_ai is not None else None
            tris_before = len(idx) // 3 if idx is not None else len(pts) // 3
            stats["triangles_before"] += tris_before
            stats["vertices_before"] += len(pts)
            node_before += tris_before

            new_pts, new_idx, vb, tb = cluster_simplify(pts, idx, voxel)
            if voxel > 0 and new_idx and len(new_idx) < (len(idx) if idx else len(pts)):
                new_pos_ai = append_accessor(doc, binchunk,
                                             [v for p in new_pts for v in p],
                                             5126, "VEC3", 34962)
                prim["attributes"]["POSITION"] = new_pos_ai
                if idx_ai is not None:
                    # 顶点数 < 65536 用 Uint16，省一半索引空间；否则 Uint32
                    itype = 5123 if len(new_pts) < 65536 else 5125
                    new_idx_ai = append_accessor(doc, binchunk, list(new_idx),
                                                 itype, "SCALAR", 34963)
                    prim["indices"] = new_idx_ai
                else:
                    # 非索引几何无法直接重建，退回原顶点顺序（保持拓扑）
                    pass
                tris_after = len(new_idx) // 3
            else:
                tris_after = tb

            stats["triangles_after"] += tris_after
            stats["vertices_after"] += (len(new_pts) if voxel > 0 else len(pts))
            node_after += tris_after

        if node_before and node_after < node_before:
            stats["nodes_simplified"] += 1
        key = category or "(未分类)"
        agg = stats["by_category"].setdefault(key, {"nodes": 0, "before": 0, "after": 0})
        agg["nodes"] += 1
        agg["before"] += node_before
        agg["after"] += node_after

    # 关键：先删除被替换的旧 accessor，再重建 BIN 丢弃其数据，体积才真正下降
    doc = prune_accessors(doc)
    doc, binchunk = compact_bin(doc, binchunk)

    # 重新打包 GLB
    json_chunk = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    json_chunk += b" " * ((4 - len(json_chunk) % 4) % 4)
    bin_data = bytes(binchunk)
    bin_data += b"\x00" * ((4 - len(bin_data) % 4) % 4)
    total = 12 + 8 + len(json_chunk) + 8 + len(bin_data)
    # v3.28.2：若重建后不比原文件更小（共享几何已被引擎高度复用时常见），
    # 保留原文件不动，避免"减面反而变大"；统计如实回传 0% 缩小。
    if total >= size_before:
        stats["size_before"] = int(size_before)
        stats["size_after"] = int(size_before)
        stats["size_reduction_percent"] = 0.0
        stats["skipped"] = True
        return stats
    stats["skipped"] = False
    out = bytearray(struct.pack("<III", 0x46546C67, 2, total))
    out += struct.pack("<II", len(json_chunk), 0x4E4F534A) + json_chunk
    out += struct.pack("<II", len(bin_data), 0x004E4942) + bin_data
    with open(path, "wb") as fh:
        fh.write(out)

    before = stats["triangles_before"] or 1
    stats["reduction_percent"] = round(
        (1 - stats["triangles_after"] / before) * 100, 1)
    stats["size_before"] = int(size_before)
    stats["size_after"] = total
    stats["size_reduction_percent"] = round((1 - total / max(1, size_before)) * 100, 1)
    return stats


def main():
    if len(sys.argv) < 3:
        print("usage: optimize_glb.py <model.glb> <preset> [elements.csv]", file=sys.stderr)
        sys.exit(2)
    path, preset = sys.argv[1], sys.argv[2]
    categories = {}
    if len(sys.argv) > 3:
        import csv
        with open(sys.argv[3], encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                categories[row["ElementId"]] = row.get("Category", "")
    s = optimize(path, preset, categories)
    print(json.dumps(s, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
