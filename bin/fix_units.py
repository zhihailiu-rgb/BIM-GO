"""v3.28.4：按修正后的单位口径重算已有 GLB 的元素表属性（无需重转 RVT）。

背景：v3.5.8~v3.28.3 的 display_value 把 elements.csv 中本已是公制
(m)/(m²) 的列又乘了 304.8/0.092903，导致面积、长度、宽度、高度全部错值；
同时车位长/车位宽等族参数（英尺）因关键词未覆盖而漏转。

本模块直接从同目录 elements.csv 重算这些字段并原地更新 GLB 的
revit_properties / revit_properties_zh / revit_properties_grouped，
仅覆盖元素表来源的字段，不动 RvtIO / 原生记录 / 系统分类注入的值。

用法：
    from fix_units import patch_glb
    patch_glb("out/model.glb", "out/elements.csv")
"""

# 作者：刘志海 · lzh11233@163.com
import json
import os
import struct
import sys

from inject_props import display_value
from zh_fields import translate_key

# v3.30.7：管井「可见性」组（原生 m_groupElemId=-5000186，旧版误归「其他」）
VISIBILITY_ORDER = ("600", "700", "800", "废", "污", "燃", "电", "给", "雨")
VISIBILITY_KEYS = set(VISIBILITY_ORDER)
VISIBILITY_ZH = {"Yes": "是", "No": "否", "True": "是", "False": "否"}


def patch_glb(glb_path, csv_path):
    if not os.path.isfile(glb_path) or not os.path.isfile(csv_path):
        return 0
    # 直接读 CSV（元素表第一列 ElementId，其余列与值）
    import csv
    rows = {}
    with open(csv_path, encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            eid = row.get("ElementId")
            if eid:
                rows[str(eid)] = row
    if not rows:
        return 0

    with open(glb_path, "rb") as fh:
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
            raw = rows.get(eid)
            if not raw:
                continue
            rp = ex.get("revit_properties") or {}
            zh = ex.get("revit_properties_zh") or {}
            grouped = ex.get("revit_properties_grouped") or {}
            changed = False
            for k, v in raw.items():
                if not v or k == "ElementId":
                    continue
                nv = display_value(k, v)
                nk = translate_key(k)
                if rp.get(k) != nv:
                    rp[k] = nv
                    changed = True
                if zh.get(nk) != nv:
                    zh[nk] = nv
                    changed = True
                for fields in grouped.values():
                    if isinstance(fields, dict) and nk in fields and fields[nk] != nv:
                        fields[nk] = nv
                        changed = True
            # v3.30.4：直径归机械组（Revit 面板口径）并带 mm；坡度四位小数
            dim = grouped.get("尺寸标注")
            if isinstance(dim, dict) and "直径" in dim:
                dia = dim.pop("直径")
                if "直径" not in (grouped.get("机械") or {}):
                    grouped.setdefault("机械", {})["直径"] = (
                        f"{round(dia, 1)} mm" if isinstance(dia, (int, float)) else dia)
                changed = True
            # v3.35.0：native_props 曾把「直径」误归「约束」组，一并迁回「机械」
            con0 = grouped.get("约束")
            if isinstance(con0, dict) and "直径" in con0:
                dia0 = con0.pop("直径")
                if "直径" not in (grouped.get("机械") or {}):
                    grouped.setdefault("机械", {})["直径"] = (
                        f"{round(dia0, 1)} mm" if isinstance(dia0, (int, float)) else dia0)
                changed = True
            mech = grouped.get("机械")
            if isinstance(mech, dict) and isinstance(mech.get("直径"), (int, float)):
                mech["直径"] = f"{round(mech['直径'], 1)} mm"
                changed = True
            con = grouped.get("约束")
            if isinstance(con, dict) and "坡度" in con:
                sv = con["坡度"]
                if isinstance(sv, (int, float)):
                    con["坡度"] = f"{sv * 100:.4f}%"
                    changed = True
                elif isinstance(sv, str) and sv.endswith("%"):
                    try:
                        con["坡度"] = f"{float(sv[:-1]):.4f}%"
                        changed = True
                    except ValueError:
                        pass
            # v3.30.7：把管井可见性字段从「其他」迁到「可见性」组，Yes/No 中文化
            src_other = grouped.get("其他")
            if isinstance(src_other, dict):
                vis = grouped.get("可见性")
                for vk in VISIBILITY_KEYS:
                    if vk in src_other:
                        val = src_other.pop(vk)
                        if isinstance(val, str) and val in VISIBILITY_ZH:
                            val = VISIBILITY_ZH[val]
                        if vis is None:
                            vis = {}
                            grouped["可见性"] = vis
                        vis[vk] = val
                        zh[vk] = val
                        changed = True
                if not src_other:
                    grouped.pop("其他", None)
            vis = grouped.get("可见性")
            if isinstance(vis, dict):
                for vk, val in list(vis.items()):
                    if isinstance(val, str) and val in VISIBILITY_ZH:
                        vis[vk] = VISIBILITY_ZH[val]
                        zh[vk] = VISIBILITY_ZH[val]
                        changed = True
                # 按 Revit 面板顺序排列 600/700/800/废/污/燃/电/给/雨
                ordered_vis = {k: vis[k] for k in VISIBILITY_ORDER if k in vis}
                for k, v in vis.items():
                    if k not in VISIBILITY_ORDER:
                        ordered_vis[k] = v
                if list(vis.keys()) != list(ordered_vis.keys()):
                    grouped["可见性"] = ordered_vis
                    changed = True
            # 机械组「系统分类」置顶
            mech = grouped.get("机械")
            if isinstance(mech, dict) and mech:
                order = ("系统分类", "系统名称", "系统类型", "系统缩写")
                ordered = {}
                for k in order:
                    if k in mech:
                        ordered[k] = mech[k]
                for k, v in mech.items():
                    if k not in order:
                        ordered[k] = v
                if list(mech.keys()) != list(ordered.keys()):
                    grouped["机械"] = ordered
                    changed = True
            if changed:
                ex["revit_properties"] = rp
                ex["revit_properties_zh"] = zh
                ex["revit_properties_grouped"] = grouped
                node["extras"] = ex
                hit += 1
        ch[1] = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ch[1] += b" " * ((4 - len(ch[1]) % 4) % 4)
        break
    out = bytearray(b"glTF" + struct.pack("<II", ver, 12 + sum(8 + len(c[1]) for c in chunks)))
    for ct, pl in chunks:
        out += struct.pack("<II", len(pl), ct) + pl
    with open(glb_path, "wb") as fh:
        fh.write(out)
    return hit


if __name__ == "__main__":
    outdir = sys.argv[1] if len(sys.argv) > 1 else "."
    glb = next((os.path.join(outdir, f) for f in sorted(os.listdir(outdir))
                if f.lower().endswith(".glb")), None)
    if glb:
        print("patched nodes:", patch_glb(glb, os.path.join(outdir, "elements.csv")))
