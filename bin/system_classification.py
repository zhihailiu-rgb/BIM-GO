"""从 RVT 原生数据离线还原 Revit「系统分类」（MEPSystemType.SystemClassification）。

背景：之前系统分类只能靠 Revit MCP 8080（需打开对应 RVT 并启动插件），
一旦 MCP 离线或换模型就整列缺失。实测 DDC 引擎导出的 properties.jsonl
完整保存了 RbsSystemType.m_basicSystemType（Revit 内置枚举整数）与
SymbolInfo.m_name（系统类型名），可 100% 准确离线还原，无需 Revit 运行。

证据链（B4-给排水(1).rvt，与 Revit 属性面板逐项核对）：
  element 3690393 → SegmentConnectorCalculation.m_idSystem → RbsPipingSystem
    → m_typeId=193691 → m_basicSystemType=23 → 湿式消防系统 ✓
  element 3688049 → system 3685888 → m_typeId=3685924 → m_basicSystemType=7 → 循环供水 ✓

枚举口径经 11 个真实 RVT 模型与 Revit API 导出交叉验证，跨项目固定。

用法：
    from system_classification import extract, apply_to_glb
    by_eid, by_type_name = extract(outdir)
    apply_to_glb(outdir, by_eid, by_type_name)
"""

# 作者：刘志海 · lzh11233@163.com
import json
import os
import struct
import sys

# Revit MEPSystemClassification 枚举整数 -> Revit 中文版属性面板「系统分类」
CLASS_CN = {
    1: "送风", 2: "回风", 3: "排风",
    7: "循环供水", 8: "循环回水",
    16: "卫生设备", 17: "通气管", 19: "家用热水", 20: "家用冷水",
    22: "其他",
    23: "湿式消防系统", 24: "干式消防系统",
    25: "预作用消防系统", 26: "其他消防系统",
}

_TYPE_CLASSES = ("RbsPipingSystemType", "RbsHvacSystemType")
_SYSTEM_CLASSES = ("RbsPipingSystem", "RbsDuctSystem")


def _jint(rec, key):
    v = rec.get(key)
    if isinstance(v, dict):
        return v.get("integer")
    return v


def _jtext(rec, key):
    v = rec.get(key)
    if isinstance(v, dict):
        return v.get("text")
    return v


def _nested_id(rec, key):
    """从 {"...": {"record": {"ElementId.m_id": {"record": {"Identifier.m_id": {"integer": "N"}}}}}} 取 N。"""
    v = rec.get(key)
    if not isinstance(v, dict):
        return None
    try:
        return v["record"]["ElementId.m_id"]["record"]["Identifier.m_id"]["integer"]
    except (KeyError, TypeError):
        return None


def extract(outdir):
    """扫描 outdir/properties.jsonl，返回 (by_eid, by_type_name)。

    by_eid: {element_id: 系统分类中文}
    by_type_name: {系统类型名: 系统分类中文}
    """
    path = os.path.join(outdir, "properties.jsonl")
    if not os.path.isfile(path):
        return {}, {}
    type_enum = {}     # type_id -> enum int
    type_name = {}     # type_id -> 系统类型名
    sys_type = {}      # system_id -> type_id
    elem_sys = {}      # element_id -> system_id
    # v3.35.0：第三通道——RbsPipingSystem.m_strName（系统名称）+ 同 owner 的
    #   MEPSystemAnalyticalCell.m_systemClassification（内部枚举）
    #   适用模型里没有 RbsSystemType.m_basicSystemType 记录的情况（如 修订版室外管线）
    sys_name = {}      # system_id -> 系统名称（如 "W 15"）
    sys_cell = {}      # system_id -> MEPSystemClassification 枚举整数
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            # 快速子串预筛，避免对 1GB 文件每行做 json.loads
            if ("m_basicSystemType" not in line and "SymbolInfo.m_name" not in line
                    and "m_typeId" not in line and "m_idSystem" not in line
                    and "RbsSystem.m_strName" not in line
                    and "MEPSystemAnalyticalCell.m_systemClassification" not in line):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            owner = str(d.get("owner") or "")
            cn = d.get("class_name") or ""
            if not owner or owner == "None":
                continue
            rec = (d.get("fields") or {}).get("record") or {}
            if cn in _TYPE_CLASSES and "RbsSystemType.m_basicSystemType" in rec:
                e = _jint(rec, "RbsSystemType.m_basicSystemType")
                if e is not None:
                    try:
                        type_enum[owner] = int(e)
                    except ValueError:
                        pass
            elif cn == "SymbolInfo":
                nm = _jtext(rec, "SymbolInfo.m_name")
                if nm:
                    type_name[owner] = nm
            elif cn in _SYSTEM_CLASSES:
                if "RbsSystem.m_typeId" in rec:
                    tid = _nested_id(rec, "RbsSystem.m_typeId")
                    if tid:
                        sys_type[owner] = str(tid)
                nm = _jtext(rec, "RbsSystem.m_strName")
                if nm:
                    sys_name[owner] = nm
            elif any(k.endswith("m_systemClassification") for k in rec):
                e = None
                for k, v in rec.items():
                    if k.endswith("m_systemClassification"):
                        e = _jint(rec, k)
                        break
                if e is not None:
                    try:
                        sys_cell[owner] = int(e)
                    except (TypeError, ValueError):
                        pass
            elif any(k.endswith("m_idSystem") or k.endswith("m_idSystem2") for k in rec):
                sid = None
                for k, v in rec.items():
                    if k.endswith("m_idSystem") or k.endswith("m_idSystem2"):
                        sid = _nested_id(rec, k)
                        if sid:
                            break
                if sid:
                    elem_sys[owner] = str(sid)

    by_eid = {}
    by_type_name = {}
    for tid, e in type_enum.items():
        cls = CLASS_CN.get(e)
        if not cls:
            continue
        nm = type_name.get(tid)
        if nm:
            by_type_name[nm] = cls
    # v3.35.0：系统名称 → 分类（用 MEPSystemAnalyticalCell 枚举）
    for sid, e in sys_cell.items():
        cls = CLASS_CN.get(e)
        if not cls:
            continue
        nm = sys_name.get(sid)
        if nm:
            by_type_name.setdefault(nm, cls)
    for eid, sid in elem_sys.items():
        tid = sys_type.get(sid)
        if tid and tid in type_enum:
            cls = CLASS_CN.get(type_enum[tid])
            if cls:
                by_eid[eid] = cls
                continue
        e = sys_cell.get(sid)
        if e is not None:
            cls = CLASS_CN.get(e)
            if cls:
                by_eid[eid] = cls
    return by_eid, by_type_name


def apply_to_glb(outdir, by_eid=None, by_type_name=None):
    """把系统分类补进 GLB 机械组（只补缺失，不覆盖已有值）。"""
    by_eid = by_eid or {}
    by_type_name = by_type_name or {}
    files = sorted(f for f in os.listdir(outdir) if f.lower().endswith(".glb"))
    if not files or (not by_eid and not by_type_name):
        return 0
    path = os.path.join(outdir, files[0])
    with open(path, "rb") as fh:
        head = fh.read(12)
        chunks = []
        while True:
            hdr = fh.read(8)
            if len(hdr) < 8:
                break
            ln, ct = struct.unpack("<II", hdr)
            chunks.append([ct, fh.read(ln)])
    ver = struct.unpack("<I", head[4:8])[0]
    hit = 0
    for ch in chunks:
        if ch[0] != 0x4E4F534A:
            continue
        doc = json.loads(ch[1].decode("utf-8").rstrip(" \x00"))
        for node in doc.get("nodes", []):
            ex = node.get("extras") or {}
            eid = str(ex.get("element_id") or "")
            cls = by_eid.get(eid)
            g = ex.get("revit_properties_grouped") or {}
            mech = g.get("机械") or {}
            zhf = ex.get("revit_properties_zh") or {}
            if not cls:
                cands = [ex.get("mep_system_type"), mech.get("系统类型"),
                         (g.get("文字") or {}).get("系统类型"), zhf.get("系统类型"),
                         # v3.35.0：按系统名称兜底（RbsPipingSystem.m_strName ↔ AnalyticalCell 枚举）
                         ex.get("mep_system"), mech.get("系统名称"), zhf.get("系统名称")]
                for cand in cands:
                    if cand and str(cand) != "$":
                        cls = by_type_name.get(cand)
                        if cls:
                            break
            if not cls:
                continue
            g = ex.get("revit_properties_grouped") or {}
            mech = g.setdefault("机械", {})
            zh = ex.get("revit_properties_zh") or {}
            changed = False
            if mech.get("系统分类") in (None, "", "$"):
                mech["系统分类"] = cls
                changed = True
            if zh.get("系统分类") in (None, "", "$"):
                zh["系统分类"] = cls
                changed = True
            if ex.get("mep_system_classification") in (None, "", "$"):
                ex["mep_system_classification"] = cls
                changed = True
            if changed:
                ex["revit_properties_grouped"] = g
                ex["revit_properties_zh"] = zh
                node["extras"] = ex
                hit += 1
        ch[1] = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ch[1] += b" " * ((4 - len(ch[1]) % 4) % 4)
        break
    out = bytearray(b"glTF" + struct.pack("<II", ver, 12 + sum(8 + len(c[1]) for c in chunks)))
    for ct, pl in chunks:
        out += struct.pack("<II", len(pl), ct) + pl
    with open(path, "wb") as fh:
        fh.write(out)
    return hit


if __name__ == "__main__":
    outdir = sys.argv[1] if len(sys.argv) > 1 else "."
    be, bt = extract(outdir)
    print("by_eid:", len(be), "by_type_name:", len(bt), "命中节点:", apply_to_glb(outdir, be, bt))
