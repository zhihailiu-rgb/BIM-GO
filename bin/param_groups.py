"""从 properties.jsonl 提取 Revit 参数分组（BuiltInParameterGroup）。

Revit 每个参数定义对象（ParamDef*）都有 ParamDef.m_groupElemId，
这是属性面板一级目录（约束/图形/文字/机械…）的权威 ID，不依赖字段名猜测。
构建映射：参数名(caption) -> Revit 分组中文名。

用法：
    from param_groups import parse_param_groups, split_by_groups
    name2group = parse_param_groups(properties_jsonl_path)
    grouped = split_by_groups(flat_props, name2group)
"""

# 作者：刘志海 · lzh11233@163.com
import json
import os
import re


# Revit 内置参数分组 ElementId -> 中文组名（对应 Revit 属性面板一级目录）
GROUP_ID_NAMES = {
    -5000100: "标识数据",
    -5000101: "尺寸标注",
    -5000102: "约束",
    -5000103: "图形",
    -5000104: "视图",
    -5000105: "材质和装饰",
    -5000106: "灯光",
    -5000107: "电气",
    -5000108: "机械",
    -5000109: "plankton",
    -5000110: "构造",
    -5000111: "结构",
    -5000112: "其他",
    -5000113: "机械",
    -5000114: "电气",
    -5000115: "通风",
    -5000116: "机械",
    -5000117: "电气",
    -5000118: "机械",
    -5000119: "其他",
    -5000120: "其他",
    -5000121: "其他",
    -5000122: "其他",
    -5000123: "文字",
    -5000124: "其他",
    -5000125: "机械-流量",
    -5000126: "机械",
    -5000127: "机械",
    -5000128: "其他",
    -5000129: "电气",
    -5000130: "电气",
    -5000131: "电气",
    -5000132: "其他",
    -5000133: "其他",
    -5000161: "尺寸标注",
    -5000173: "尺寸标注",
    -5000175: "尺寸标注",
    -5000186: "可见性",   # v3.30.7：管井「可见性」组（600/700/800/废/污/燃/电/给/雨 复选）
}

# 已确认的分组（来自实测样例）覆盖上面的猜测；未知 ID 归入"其他"
GROUP_ORDER = ["约束", "图形", "文字", "材质和装饰", "尺寸标注", "机械", "机械-流量", "电气", "标识数据", "转换信息", "其他"]

# 引擎派生字段（不是 Revit 原生参数，无 ParamDef）——归入专门的"转换信息"组
# v3.5.12：系统三字段从"系统名称/系统分类/系统类型"改为 IFC 前缀——
# 原生三字段(CSV 实例属性)按 ParamDef 归入"文字"组，IFC 派生的另起名字避免覆盖/重复。
DERIVED_FIELDS = {
    "IfcClass", "面积来源", "体积来源", "ElementId", "类别标识", "类别ID", "类别名称",
    "类型ID", "标高ID", "标高归属方式", "Revit版本", "GlobalIdSource", "Triangles",
    "Disposition", "mep_system",
    "IFC系统名称", "IFC系统分类", "IFC系统类型",
}

# 引擎按公制重命名后的字段 -> Revit 原始参数名（用于查 ParamDef 分组）
FIELD_ALIASES = {
    "面积 (m²)": "面积", "净表面积 (m²)": "净表面积", "体积 (m³)": "体积",
    "标高": "标高", "类别": "类别", "类型名称": "类型名称", "族": "族",
}
# 内置字段兜底分组（引擎给的内置参数 group id 常为 -1，无有效分组）
BUILTIN_GROUP_FALLBACK = {
    "类别": "标识数据", "族": "标识数据", "类型名称": "标识数据", "标高": "约束",
    "面积 (m²)": "尺寸标注", "体积 (m³)": "尺寸标注", "净表面积 (m²)": "尺寸标注",
    "长度 (m)": "尺寸标注", "宽度 (m)": "尺寸标注", "高度 (m)": "尺寸标注",
}

# v3.13.0：只改显示名，分组仍按原始字段的 ParamDef.m_groupElemId 判定。
# 注意：CSV 列「楼层」就是 Revit「文字」组的「楼层」参数（实测旧模型值=埋地、
# 车库机电模型值=B1F）。v3.5.12 曾把它改名「系统名称」，导致楼层值伪装成系统名称
# （如 element_4802454 显示"系统名称=B1F"），属模型特定误判，已移除。
DISPLAY_RENAME = {
    "查找表名称": "查找名称",  # Revit 编辑类型"文字"组显示"查找名称"
}

# v3.5.12：强制分组覆盖——某些参数有多个 ParamDef 定义（如"系统类型"同时有
# -5000100 标识数据 / -5000123 文字），parse 取到前者，但属性面板实际显示在"文字"组。
FORCE_GROUP = {
    "系统类型": "文字",
}


def parse_param_groups(jsonl_path):
    """解析 properties.jsonl，返回 {参数名: Revit分组中文名}。"""
    if not jsonl_path or not os.path.isfile(jsonl_path):
        return {}
    name2group = {}
    with open(jsonl_path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except Exception:
                continue
            if "ParamDef" not in str(d.get("class_name") or ""):
                continue
            rec = (d.get("fields") or {}).get("record", {})
            gid_m = re.search(r'"integer":\s*"(-?\d+)"', json.dumps(rec.get("ParamDef.m_groupElemId", {})))
            cap_m = re.search(r'"text":\s*"([^"]+)"', json.dumps(rec.get("ParamDef.m_caption", {}), ensure_ascii=False))
            if not (gid_m and cap_m):
                continue
            gid = int(gid_m.group(1))
            cap = cap_m.group(1)
            if cap and cap not in name2group:
                name2group[cap] = GROUP_ID_NAMES.get(gid, "其他")
    return name2group


def split_by_groups(flat_props, name2group):
    """把扁平属性字典按 Revit 分组重组：{组名: {字段: 值}}。"""
    out = {}
    for k, v in (flat_props or {}).items():
        if k in DERIVED_FIELDS:
            out.setdefault("转换信息", {})[k] = v
            continue
        alias = FIELD_ALIASES.get(k, "")
        # 若 ParamDef 映射返回"其他"（内置参数常无有效 group id），用兜底表
        g = name2group.get(k)
        if g in (None, "其他"):
            g = BUILTIN_GROUP_FALLBACK.get(k) or (name2group.get(alias) if alias else None) or "其他"
        # v3.5.12：强制分组覆盖（如"系统类型"多 ParamDef，属性面板实际在文字组）
        g = FORCE_GROUP.get(k, g)
        # v3.5.12：还原 Revit 属性面板显示名（分组仍按原始字段判定）
        disp = DISPLAY_RENAME.get(k, k)
        out.setdefault(g, {})[disp] = v
    # 按标准顺序排列
    ordered = {}
    for g in GROUP_ORDER:
        if g in out:
            ordered[g] = out[g]
    for g in out:
        if g not in ordered:
            ordered[g] = out[g]
    return ordered


def main():
    import sys
    if len(sys.argv) < 2:
        print("usage: param_groups.py <properties.jsonl>", file=sys.stderr)
        sys.exit(2)
    m = parse_param_groups(sys.argv[1])
    print("参数分组映射数:", len(m))
    from collections import Counter
    for g, c in Counter(m.values()).most_common():
        print("  %-12s %d" % (g, c))


if __name__ == "__main__":
    main()
