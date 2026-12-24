"""Binary FBX reader (the subset Revit writes) — no external dependencies.

Provides: parse(path) -> {"version", "nodes"} and helpers to reach
Objects/Geometry/Model plus Connections, enough to pull one mesh by element id.
"""

# 作者：刘志海 · lzh11233@163.com
import struct
import zlib

MAGIC = b"Kaydara FBX Binary  \x00"


def _read_prop(buf, off, big):
    t = buf[off:off + 1]
    off += 1
    if t == b"Y":
        return struct.unpack_from("<h", buf, off)[0], off + 2
    if t == b"C":
        return bool(buf[off]), off + 1
    if t == b"I":
        return struct.unpack_from("<i", buf, off)[0], off + 4
    if t == b"F":
        return struct.unpack_from("<f", buf, off)[0], off + 4
    if t == b"D":
        return struct.unpack_from("<d", buf, off)[0], off + 8
    if t == b"L":
        return struct.unpack_from("<q", buf, off)[0], off + 8
    if t in (b"S", b"R"):
        n = struct.unpack_from("<I", buf, off)[0]
        off += 4
        raw = buf[off:off + n]
        off += n
        return (raw.decode("utf-8", "replace") if t == b"S" else raw), off
    if t in (b"f", b"d", b"l", b"i", b"b"):
        alen, enc, clen = struct.unpack_from("<III", buf, off)
        off += 12
        raw = buf[off:off + clen]
        off += clen
        if enc == 1:
            raw = zlib.decompress(raw)
        fmt = {b"f": "f", b"d": "d", b"l": "q", b"i": "i", b"b": "b"}[t]
        # ArrayLength is the element count, not a byte length
        return list(struct.unpack_from("<" + fmt * alen, raw, 0)), off
    raise ValueError("unknown FBX property type %r at %d" % (t, off))


def _read_node(buf, off, big):
    if big:
        end, nprops, _plen = struct.unpack_from("<QQQ", buf, off)
        off += 24
    else:
        end, nprops, _plen = struct.unpack_from("<III", buf, off)
        off += 12
    name_len = buf[off]
    off += 1
    if end == 0:
        return None, 0
    name = buf[off:off + name_len].decode("ascii", "replace")
    off += name_len
    props = []
    for _ in range(nprops):
        v, off = _read_prop(buf, off, big)
        props.append(v)
    children = []
    while off < end:
        child, noff = _read_node(buf, off, big)
        if child is None or noff == 0:
            break
        children.append(child)
        off = noff
    return {"name": name, "props": props, "children": children}, end


def parse(path):
    data = open(path, "rb").read()
    if not data.startswith(MAGIC):
        raise ValueError("not a binary FBX file")
    version = struct.unpack_from("<I", data, 23)[0]
    big = version >= 7500
    off = 27
    nodes = []
    while True:
        node, noff = _read_node(data, off, big)
        if node is None or noff == 0:
            break
        nodes.append(node)
        off = noff
    return {"version": version, "nodes": nodes}


def child(node, name):
    for c in node["children"]:
        if c["name"] == name:
            return c
    return None


def child_array(node, name):
    c = child(node, name)
    if not c or not c["props"]:
        return None
    return c["props"][0]


def find_all(root, name, out=None):
    out = out if out is not None else []
    for n in root:
        if n["name"] == name:
            out.append(n)
        find_all(n["children"], name, out)
    return out


def objects_and_links(doc):
    """Return (models, geometries, links) with links mapping child id -> parent id."""
    objects = next((n for n in doc["nodes"] if n["name"] == "Objects"), None)
    if objects is None:
        raise ValueError("no Objects section")
    models, geoms = {}, {}
    for node in objects["children"]:
        if node["name"] == "Model" and node["props"]:
            models[node["props"][0]] = {"name": node["props"][1], "node": node}
        elif node["name"] == "Geometry" and node["props"]:
            geoms[node["props"][0]] = node
    links = {}
    conns = next((n for n in doc["nodes"] if n["name"] == "Connections"), None)
    if conns:
        for c in conns["children"]:
            if c["name"] == "C" and len(c["props"]) >= 3 and c["props"][0] == "OO":
                links[c["props"][1]] = c["props"][2]
    return models, geoms, links

