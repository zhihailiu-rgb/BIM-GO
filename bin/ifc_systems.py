"""从 IFC4 提取 MEP 系统归属（系统名 + 成员构件 GlobalId）。

比 Connector 连通图更准确：IFC4 引擎导出了 IfcDistributionSystem
（系统对象，名称即 Revit 的"系统名称"，如"车库冲洗给水 1"）
和 IfcRelAssignsToGroup（系统→成员构件关系）。

成员构件通过 GlobalId 关联 GLB 节点 extras.revit_properties.GlobalId。
用法:
    python ifc_systems.py model.ifc systems.json
输出 systems.json:
    {
      "systems": [ {"name": "...", "count": N, "global_ids": [...]} ],
      "guid_to_system": {"GlobalId": "系统名"}
    }
"""

# 作者：刘志海 · lzh11233@163.com
import json
import re
import sys


def ifc_decode(s):
    """解码 IFC \\X2\\....\\X0\\ 的 UTF-16BE 中文转义。"""
    def repl(m):
        return bytes.fromhex(m.group(1)).decode("utf-16-be", errors="replace")
    return re.sub(r"\\X2\\([0-9A-Fa-f]+)\\X0\\", repl, s)


def parse_ifc(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()

    # 所有实体行: #id=CLASS(args);
    entities = {}
    for m in re.finditer(r"#(\d+)=([A-Z0-9_]+)\((.*?)\);", text, re.S):
        entities[int(m.group(1))] = (m.group(2), m.group(3))

    # 系统对象: (guid, owner, Name, Description, ObjectType, OperationType, PredefinedType)
    # IFC4 映射：Name=系统名称, ObjectType=系统类型, PredefinedType=系统分类(常 NOTDEFINED)
    systems = {}       # eid -> 系统名称
    sys_meta = {}      # eid -> {name, type, classification}
    for eid, (cls, body) in entities.items():
        if cls != "IFCDISTRIBUTIONSYSTEM":
            continue
        parts = split_args(body)
        def val(idx):
            if len(parts) <= idx:
                return ""
            return ifc_decode(parts[idx].strip().strip("'"))
        name = val(2)
        object_type = val(4)          # Revit 系统类型，如"防排烟系统"
        predefined = val(6).strip("'")  # 系统分类枚举，常 .NOTDEFINED.
        classification = "" if "NOTDEFINED" in predefined else predefined.strip(".")
        # IFC 常不填 PredefinedType；从系统类型名推导分类（送风/回风/排风/防排烟…）
        if not classification and object_type:
            for kw in ("防排烟", "送风", "回风", "排风", "新风", "给水", "排水", "热水", "消防"):
                if kw in object_type:
                    classification = kw
                    break
        systems[eid] = name
        sys_meta[eid] = {
            "name": name,
            "type": object_type,
            "classification": classification,
        }

    # 系统→成员: IFCRELASSIGNSTOGROUP(..., RelatedObjects, ..., RelatingGroup)
    guid_to_system = {}
    guid_to_meta = {}
    system_members = {eid: [] for eid in systems}
    for eid, (cls, body) in entities.items():
        if cls != "IFCRELASSIGNSTOGROUP":
            continue
        parts = split_args(body)
        # 找 array (...) 和最后的 group ref
        group_ref = None
        member_refs = []
        for p in parts:
            pm = re.fullmatch(r"\s*#(\d+)\s*", p)
            if pm:
                group_ref = int(pm.group(1))
            elif p.strip().startswith("("):
                member_refs = [int(x) for x in re.findall(r"#(\d+)", p)]
        if group_ref not in systems:
            continue
        sysname = systems[group_ref]
        for ref in member_refs:
            ent = entities.get(ref)
            if not ent:
                continue
            # 成员实体的第一个参数是 GlobalId
            args = split_args(ent[1])
            if args:
                guid = args[0].strip().strip("'")
                if guid:
                    guid_to_system[guid] = sysname
                    guid_to_meta[guid] = sys_meta.get(group_ref, {})
                    system_members[group_ref].append(guid)

    result = []
    for seid, name in systems.items():
        members = sorted(set(system_members.get(seid, [])))
        if not members:
            continue
        meta = sys_meta.get(seid, {})
        result.append({"name": name, "type": meta.get("type", ""),
                       "classification": meta.get("classification", ""),
                       "count": len(members), "global_ids": members})
    result.sort(key=lambda x: -x["count"])
    return result, guid_to_system, guid_to_meta


def parse_ifc_identity(path):
    """从 IFC4 的 Revit_* 属性集提取属性，按 GlobalId 分组映射。

    引擎把 Revit 属性分到多个 Pset：
      Revit_Parameters（实例参数）/ Revit_Identity（身份）/
      Revit_Parameters_FamilyCache（类型参数）/ Revit_Parameters_FormulaCache（公式参数）
    同名字段（如"系统类型"）可能出现在不同分组，必须分别存储，不能混。
    CSV 只有扁平值，这些分组信息只在 IFC 里。

    返回 {GlobalId: {分组中文名: {字段: 值}}}，例如：
      {"0cq...": {"实例参数": {"系统类型": "压力废水"},
                  "身份信息": {"创建的阶段": "新构造", ...}}}
    """
    # IFC 属性集名 -> 友好分组名
    GROUP_MAP = {
        "Revit_Parameters": "实例参数",
        "Revit_Identity": "身份信息",
        "Revit_Parameters_FamilyCache": "类型参数",
        "Revit_Parameters_FormulaCache": "公式参数",
        "Pset_PipeFittingTypeCommon": "管件类型",
        "Pset_PipeSegmentTypeCommon": "管段类型",
        "Pset_DuctFittingTypeCommon": "风管管件类型",
        "Pset_DuctSegmentTypeCommon": "风管类型",
        "Pset_EnvironmentalImpactIndicators": "环境指标",
    }
    # 身份字段：IFC属性名 -> 中文键
    IDENTITY_FIELDS = {
        "PhaseCreated": "创建的阶段", "Class": "类别标识", "TypeId": "类型ID",
        "FamilyName": "族名称", "TypeName": "类型名称", "LevelName": "标高名称",
        "LevelId": "标高ID", "CategoryId": "类别ID", "CategoryName": "类别名称",
        "SavedRevitVersion": "Revit版本", "StoreyAssignment": "标高归属方式",
    }

    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    entities = {}
    for m in re.finditer(r"#(\d+)=([A-Z0-9_]+)\((.*?)\);", text, re.S):
        entities[int(m.group(1))] = (m.group(2), m.group(3))

    # 属性集 -> {分组名: {字段: 值}}
    pset_fields = {}
    for eid, (cls, body) in entities.items():
        if cls != "IFCPROPERTYSET":
            continue
        parts = split_args(body)
        if len(parts) < 5:
            continue
        name = ifc_decode(parts[2].strip().strip("'"))
        group = GROUP_MAP.get(name)
        if not group:
            continue
        prop_ids = re.findall(r"#(\d+)", parts[4])
        fields = {}
        for pid in prop_ids:
            ent = entities.get(int(pid))
            if not ent or ent[0] != "IFCPROPERTYSINGLEVALUE":
                continue
            ps = split_args(ent[1])
            if len(ps) < 3:
                continue
            raw_name = ifc_decode(ps[0].strip().strip("'"))
            # 身份字段用中文键；其余保留 IFC 属性原名（如"系统类型"本来就是中文）
            pname = IDENTITY_FIELDS.get(raw_name, raw_name)
            vm = re.search(r"IFC(?:LABEL|INTEGER|REAL|IDENTIFIER|BOOLEAN)\((.*?)\)", ps[2], re.S)
            if not vm:
                continue
            raw = vm.group(1).strip()
            if raw.startswith("'") and raw.endswith("'"):
                val = ifc_decode(raw[1:-1])
            else:
                val = raw
            if val and val != "$":
                fields[pname] = val
        if fields:
            pset_fields[eid] = (group, fields)

    # 关联到构件
    guid_to_groups = {}
    for eid, (cls, body) in entities.items():
        if cls != "IFCRELDEFINESBYPROPERTIES":
            continue
        parts = split_args(body)
        pset_ref, members = None, []
        for p in parts:
            pm = re.fullmatch(r"\s*#(\d+)\s*", p)
            if pm:
                pset_ref = int(pm.group(1))
            elif p.strip().startswith("("):
                members = [int(x) for x in re.findall(r"#(\d+)", p)]
        if pset_ref not in pset_fields:
            continue
        group, fields = pset_fields[pset_ref]
        for ref in members:
            ent = entities.get(ref)
            if not ent:
                continue
            gargs = split_args(ent[1])
            if gargs:
                guid = gargs[0].strip().strip("'")
                if guid:
                    guid_to_groups.setdefault(guid, {}).setdefault(group, {}).update(fields)
    return guid_to_groups


def split_args(s):
    """按顶层逗号切分 IFC 参数（忽略括号/引号内的逗号）。"""
    out, cur, depth, quoted = [], [], 0, False
    i = 0
    while i < len(s):
        c = s[i]
        if c == "'":
            quoted = not quoted
            cur.append(c)
        elif c in "([" and not quoted:
            depth += 1
            cur.append(c)
        elif c in ")]" and not quoted:
            depth -= 1
            cur.append(c)
        elif c == "," and depth == 0 and not quoted:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    if cur:
        out.append("".join(cur))
    return out


def main():
    if len(sys.argv) < 3:
        print("usage: ifc_systems.py <model.ifc> <systems.json>", file=sys.stderr)
        sys.exit(2)
    systems, guid_map, guid_meta = parse_ifc(sys.argv[1])
    out = {
        "systems": systems,
        "guid_to_system": guid_map,
        "guid_to_meta": guid_meta,
        "_note": "从 IFC4 IfcDistributionSystem + IfcRelAssignsToGroup 提取；GlobalId 对接 GLB 节点",
    }
    with open(sys.argv[2], "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)
    print("系统数:", len(systems), "构件映射数:", len(guid_map))
    for s in systems[:12]:
        print("  %-24s 类型=%-12s %d 构件" % (s["name"], s.get("type", ""), s["count"]))


if __name__ == "__main__":
    main()
