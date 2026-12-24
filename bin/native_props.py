"""从 DDC properties.jsonl 的原生 Revit 对象记录还原核心机电属性（离线最后一道兜底）。

背景：B4-给排水(1).rvt 的 RvtIO --full-json 未产出，DDC 的 properties.jsonl 也未
保存 RbsPipeCurve 的 BuiltInParameter 参数行，但原生对象记录里完整保存了
几何/水力数值。实测 element_3688049 与 Revit 属性面板逐项核对：
  PipeDomainDesignPropertyManager.m_dOuterDiameter = 0.1979167 ft → 60.3 mm（外径）
  PipeDomainDesignPropertyManager.m_dInnerDiameter = 0.17225 ft   → 52.5 mm（内径）
  RbsCurve.m_dWidthOrDiameter = 0.164042 ft                      → 50.0 mm（尺寸/直径）
  RbsCurve.m_dOffsetStart / m_dOffsetEnd = 13.7795 ft            → 4200.0 mm（起/终点中间高程）
  GCurve.m_endParams 差值 = 59.5157 ft                           → 18140.4 mm（长度）
  RbsCurve.m_eHorOffset / m_eVertOffset = 0                      → 中心 / 中

三通道互补（全部离线、读 RVT 自身数据）：
  1) RvtIO compact/full → 全量 BuiltInParameter + 共享参数
  2) system_classification → MEPSystemType.SystemClassification 枚举
  3) 本模块 → 原生对象记录的几何/水力数值（前两通道缺失时补底）

用法：
    from native_props import extract, apply_to_glb
    props = extract(outdir)              # {element_id: {中文组: {字段: 值}}}
    apply_to_glb(outdir, props)
"""

# 作者：刘志海 · lzh11233@163.com
import json
import os
import struct
import sys

FT_TO_MM = 304.8

HORIZ_ENUM = {"0": "中心", "1": "左", "2": "右"}
VERT_ENUM = {"0": "中", "1": "底", "2": "顶"}

KEEP_ZERO = {"速度", "压降", "摩擦", "摩擦系数", "雷诺数", "其他流量", "流量"}


def _num(d, key):
    v = d.get(key)
    if isinstance(v, dict):
        v = v.get("number")
    return float(v) if isinstance(v, (int, float)) else None


def _int(d, key):
    v = d.get(key)
    if isinstance(v, dict):
        v = v.get("integer")
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _nested_id(d, key):
    v = d.get(key)
    if not isinstance(v, dict):
        return None
    try:
        return v["record"]["ElementId.m_id"]["record"]["Identifier.m_id"]["integer"]
    except (KeyError, TypeError):
        return None


def _mm(v, nd=1):
    return round(v * FT_TO_MM, nd) if v is not None else None


def extract(outdir):
    """扫描 outdir/properties.jsonl，返回 {element_id: {中文组: {字段: 值}}}。"""
    path = os.path.join(outdir, "properties.jsonl")
    if not os.path.isfile(path):
        return {}
    native = {}   # owner -> {字段: 值}
    out = {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not any(t in line for t in ("RbsCurve.", "PipeDomainDesignPropertyManager.",
                                           "MEPAnalyticalSegment.", "GCurve.m_endParams")):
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
            slot = native.setdefault(owner, {})
            if cn in ("RbsPipeCurve", "RbsDuctCurve", "RbsFlexPipeCurve"):
                slot["_is_curve"] = True
                w = _num(rec, "RbsCurve.m_dWidthOrDiameter")
                h = _num(rec, "RbsCurve.m_dHeight")
                so = _num(rec, "RbsCurve.m_dOffsetStart")
                eo = _num(rec, "RbsCurve.m_dOffsetEnd")
                he = _int(rec, "RbsCurve.m_eHorOffset")
                ve = _int(rec, "RbsCurve.m_eVertOffset")
                lid = _nested_id(rec, "RbsCurve.m_idLevelStart")
                if lid:
                    slot["_level_start"] = lid
                if w is not None:
                    if cn == "RbsPipeCurve":
                        slot["尺寸"] = _mm(w)
                        slot["直径"] = _mm(w)
                    else:
                        slot["宽度"] = _mm(w)
                if h is not None and cn != "RbsPipeCurve":
                    slot["高度"] = _mm(h)
                if so is not None:
                    slot["起点中间高程"] = _mm(so)
                    if eo is not None and abs(so - eo) < 1e-6:
                        slot["中间高程"] = _mm(so)
                if eo is not None:
                    slot["端点中间高程"] = _mm(eo)
                if he is not None and str(he) in HORIZ_ENUM:
                    slot["水平对正"] = HORIZ_ENUM[str(he)]
                if ve is not None and str(ve) in VERT_ENUM:
                    slot["垂直对正"] = VERT_ENUM[str(ve)]
            elif cn == "PipeDomainDesignPropertyManager":
                od = _num(rec, "PipeDomainDesignPropertyManager.m_dOuterDiameter")
                id_ = _num(rec, "PipeDomainDesignPropertyManager.m_dInnerDiameter")
                if od is not None:
                    slot["外径"] = _mm(od)
                    slot["_od_ft"] = od
                if id_ is not None:
                    slot["内径"] = _mm(id_)
                for key, fname in (
                    ("m_dVelocity", "速度"), ("m_dPressureDrop", "压降"),
                    ("m_dFriction", "摩擦"), ("m_dFrictionFactor", "摩擦系数"),
                    ("m_dReynoldsNumber", "雷诺数"), ("m_dAdditionalFlow", "其他流量"),
                    ("m_dRelativeRoughness", "相对粗糙度"),
                ):
                    v = _num(rec, "PipeDomainDesignPropertyManager." + key)
                    if v is not None and (v != 0 or fname in KEEP_ZERO):
                        slot[fname] = round(v, 8) if 0 < abs(v) < 0.001 else round(v, 4)
            elif cn == "MEPAnalyticalSegment":
                if "内径" not in slot:
                    v = _num(rec, "MEPAnalyticalSegment.m_innerDiameter")
                    if v is not None:
                        slot["内径"] = _mm(v)
            elif cn == "GLine" and slot.get("_is_curve"):
                ep = rec.get("GCurve.m_endParams")
                if isinstance(ep, dict) and isinstance(ep.get("array"), list) and len(ep["array"]) >= 2:
                    a, b = _num({"v": ep["array"][0]}, "v"), _num({"v": ep["array"][1]}, "v")
                    if a is not None and b is not None and abs(b - a) > 0:
                        slot["长度"] = _mm(abs(b - a))

    # 顺序无关：水平管段顶/底高程 = 中间高程 ± 外径/2
    for slot in native.values():
        od = slot.get("_od_ft")
        if od is not None and "中间高程" in slot:
            half = od * FT_TO_MM / 2
            slot["顶部高程"] = round(slot["中间高程"] + half, 1)
            slot["底部高程"] = round(slot["中间高程"] - half, 1)

    # 分组：与 Revit 属性面板一级目录一致
    # v3.30.4：Revit 属性面板「直径」在机械组（尺寸标注组只放外径/内径/尺寸/长度）
    DIM = {"尺寸", "外径", "内径", "长度", "宽度", "高度"}
    MECH = {"直径", "起点中间高程", "端点中间高程", "中间高程",
            "顶部高程", "底部高程", "参照标高", "水平对正", "垂直对正"}
    FLOW = {"速度", "压降", "摩擦", "摩擦系数", "雷诺数", "其他流量", "相对粗糙度"}
    for eid, slot in native.items():
        g = {}
        for k, v in slot.items():
            if k.startswith("_"):
                continue
            grp = "尺寸标注" if k in DIM else "约束" if k in MECH else "机械-流量" if k in FLOW else "机械"
            g.setdefault(grp, {})[k] = v
        if g:
            out[eid] = g
    return out


def apply_to_glb(outdir, props):
    """补齐 GLB 缺失字段；参照标高沿用节点已有「标高」值。"""
    if not props:
        return 0
    files = sorted(f for f in os.listdir(outdir) if f.lower().endswith(".glb"))
    if not files:
        return 0
    try:
        from rvtio_props import _should_correct, zh_field
    except Exception:  # noqa: BLE001
        _should_correct, zh_field = lambda *a: False, lambda x: x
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
            src = props.get(eid)
            if not src:
                continue
            g = ex.get("revit_properties_grouped") or {}
            zh = ex.get("revit_properties_zh") or {}
            level_name = (g.get("约束") or {}).get("标高") or (g.get("其他") or {}).get("标高名称")
            changed = False
            for gname, fields in src.items():
                dst = g.setdefault(gname, {})
                for k, v in fields.items():
                    nk = zh_field(k)
                    if nk not in dst or _should_correct(nk, dst[nk], v):
                        dst[nk] = v
                        changed = True
                    if nk not in zh or _should_correct(nk, zh[nk], v):
                        zh[nk] = v
                        changed = True
            if level_name and not (g.get("约束") or {}).get("参照标高"):
                g.setdefault("约束", {})["参照标高"] = level_name
                zh.setdefault("参照标高", level_name)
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
    p = extract(outdir)
    print("native props elements:", len(p))
    print("3688049:", json.dumps(p.get("3688049"), ensure_ascii=False, indent=1))
