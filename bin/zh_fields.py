"""Revit 内置参数/元素表列名 英文 → 中文（Revit 中文版标准叫法）。

只翻译「字段名」，不翻译「字段值」：
  · 字段名的中英对照是 Revit 内置参数的标准映射，确定且稳定；
  · 字段值（尤其枚举）底层是数字代码，中文标签只存在于 Revit 语言包，
    不在 RVT 文件与转换引擎输出中，无法从文件可靠反推，故保持原值。

用法：
    from zh_fields import translate_keys
    zh = translate_keys(raw_dict)   # {'Category':'Pipes'} -> {'类别':'Pipes'}
"""

# 作者：刘志海 · lzh11233@163.com
import re

# 元素表(elements.csv)与属性图中的标准列名 → Revit 中文版对应字段
FIELD_ZH = {
    # 身份 / 分类
    "ElementId": "元素ID", "GlobalId": "全局ID", "UniqueId": "唯一ID",
    "Category": "类别", "IfcClass": "IFC类别", "Family": "族",
    "Type Name": "类型名称", "Type Mark": "类型标记", "Mark": "标记",
    "Level": "标高", "Function": "功能", "Structural": "结构",
    # 尺寸 / 几何量
    "Length (m)": "长度 (m)", "Width (m)": "宽度 (m)", "Height (m)": "高度 (m)",
    "Perimeter (m)": "周长 (m)", "Depth (m)": "深度 (m)",
    "Area (m²)": "面积 (m²)", "Volume (m³)": "体积 (m³)",
    "NetArea (m²)": "净面积 (m²)", "GrossArea (m²)": "总面积 (m²)",
    "NetSideArea (m²)": "净侧面面积 (m²)", "GrossSideArea (m²)": "总侧面面积 (m²)",
    "NetVolume (m³)": "净体积 (m³)", "GrossVolume (m³)": "总体积 (m³)",
    "NetSurfaceArea (m²)": "净表面积 (m²)",
    "CrossSectionArea (m²)": "截面面积 (m²)",
    "Thickness": "厚度", "Offset": "偏移", "H1": "高度1", "W1": "宽度1",
    "b": "宽度b", "h": "高度h", "L": "长度L",
    # 来源 / 构造
    "Area Source": "面积来源", "Volume Source": "体积来源",
    "Base Extension Distance": "底部延伸距离", "Base Offset (m)": "底部偏移 (m)",
    "Top Extension Distance": "顶部延伸距离", "Top Offset (m)": "顶部偏移 (m)",
    "Height Offset From Level (m)": "距标高偏移 (m)",
    "Unconnected Height": "未连接高度", "Width on side 1": "侧面1宽度",
    "Width on side 2": "侧面2宽度", "Coarse Scale Fill Color": "粗略填充颜色",
    "Span Direction": "跨度方向", "Use Annotation Scale": "使用注释比例",
    "Symbol at End 1 Default": "端点1符号(默认)", "Symbol at End 2 Default": "端点2符号(默认)",
    "WALL_BASE_OFFSET_COMPUTED": "墙底部偏移(计算)", "WALL_HEIGHT_PARAM": "墙高度参数",
    "WALL_FAKE_END_PARAM_0": "墙端点参数0", "WALL_FAKE_END_PARAM_1": "墙端点参数1",
    # 内置参数（properties.jsonl 中的 builtin_label）
    "System Classification": "系统分类", "System Type": "系统类型",
    "System Name": "系统名称", "System Abbreviation": "系统缩写",
    "Diameter": "直径", "Nominal Diameter": "公称直径",
    "Outer Diameter": "外径", "Inner Diameter": "内径",
    "Radius": "半径", "Length": "长度", "Width": "宽度", "Height": "高度",
    "Area": "面积", "Volume": "体积", "Slope": "坡度",
    "Elevation": "标高", "Default Elevation": "默认标高",
    "Top Elevation": "顶部标高", "Bottom Elevation": "底部标高",
    "Top Offset": "顶部偏移", "Base Offset": "底部偏移",
    "Description": "说明", "Type Comments": "类型注释", "Comments": "备注",
    "Keynote": "注释记号", "Manufacturer": "制造商", "Model": "型号",
    "Assembly Code": "装配代码", "Cost": "成本", "URL": "网址",
    "Flow": "流量", "Velocity": "流速", "Air Flow": "风量",
    "Pressure Drop": "压降", "Angle": "角度",
    "Connector Type": "连接类型", "Connection Type": "连接类型",
    "Material": "材质", "Grade": "等级", "Species": "树种",
    "Flow Direction": "流向", "Flow Configuration": "流量配置",
    "Loss Method": "损失方法", "K Coefficient": "局部阻力系数",
    "Fixture Units": "卫生器具单位", "Utility": "用途",
    "Allow Slope Adjustments": "允许坡度调整", "Primary Connector": "主连接器",
    "Connector Gender Type": "连接器公母类型", "Connector Joint Type": "连接器接头类型",
    "Engagement Length": "接合长度", "Angle of Deflection": "偏转角",
    "Radius": "半径", "Subclass": "子类", "Keywords": "关键字",
    "Property Set Name": "属性集名称",
    # v3.20.0：RvtIO compact JSON 带来的原生参数名（Revit 中文版叫法）
    "Pipe Segment": "管段", "Bend or Fitting": "弯头或管件",
    "Bend Radius": "弯曲半径", "Size": "尺寸", "Size Lock": "尺寸锁定",
    "Horizontal Justification": "水平对正", "Vertical Justification": "垂直对正",
    "Use Annotation Scale": "使用注释比例", "Design Option": "设计选项",
    "Family and Type": "族与类型", "Type": "类型", "Type Id": "类型ID",
    "OffsetHeight": "偏移高度", "OffsetWidth": "偏移宽度",
    "IsCustom": "自定义", "Revit Version": "Revit版本",
    # 转换信息元数据（非 KEEP_ENGLISH 的技术标识）
    "GlobalIdSource": "全局ID来源", "Triangles": "三角面数",
    "Disposition": "处理状态", "Category": "类别",
    "HostElementId": "宿主元素ID",
    # 族参数常见名（含意大利语族，交付方老模型中存在）
    "Altezza": "高度", "Altezza da terra": "离地高度",
    "Distanza dal muro": "距墙距离", "Profondità": "深度",
    "Centro moduli": "模块中心", "N moduli": "模块数",
    # MagiCAD 插件自定义参数（南京路项目）
    "OpeningElevation": "洞口标高", "OpeningLocation": "洞口位置",
    "OpeningSize": "洞口尺寸", "OpeningMepSize": "洞口机电尺寸",
    "OpeningMepSystem": "洞口机电系统", "magi_owner": "MagiCAD所有者",
    "MC Shape Text": "MC形状文字", "MC_Equipment_Prefix": "MC设备前缀",
    "MC_Equipment_Serial_Number": "MC设备序列号",
    "MC_Stand_Pipe_Prefix": "MC立管前缀",
    # v3.24.0：RvtIO full.json ParameterDefinitions.BuiltInParameter → Revit 中文版属性面板字段名
    # 跨项目固定英文名，故可一次覆盖所有模型的机械/约束/尺寸标注/机械-流量字段。
    "RBS_SYSTEM_NAME_PARAM": "系统名称",
    "RBS_PIPING_SYSTEM_TYPE_PARAM": "系统类型",
    "RBS_DUCT_SYSTEM_TYPE_PARAM": "系统类型",
    "RBS_DUCT_PIPE_SYSTEM_ABBREVIATION_PARAM": "系统缩写",
    "RBS_SYSTEM_ABBREVIATION_PARAM": "系统缩写",
    "RBS_PIPE_SEGMENT_PARAM": "管道类型",
    "RBS_PIPE_CLASS_PARAM": "规格/类型",
    "RBS_PIPE_MATERIAL_PARAM": "材质",
    "RBS_PIPE_ROUGHNESS_PARAM": "粗糙度",
    "RBS_CURVETYPE_ROUGHNESS_PARAM": "粗糙度",
    "RBS_PIPE_FLUID_TEMPERATURE_PARAM": "介质温度",
    "RBS_PIPE_FLUID_TYPE_PARAM": "介质类型",
    "RBS_PIPE_INVERT_ELEVATION": "管内底标高",
    "RBS_SECTION": "剖面",
    "RBS_CURVE_SURFACE_AREA": "面积",
    "RBS_PIPE_DIAMETER_PARAM": "尺寸",
    "RBS_CURVE_DIAMETER_PARAM": "直径",
    "RBS_PIPE_OUTER_DIAMETER": "外径",
    "RBS_PIPE_INNER_DIAM_PARAM": "内径",
    "CURVE_ELEM_LENGTH": "长度",
    "RBS_REFERENCE_OVERALLSIZE": "整体尺寸",
    "RBS_REFERENCE_FREESIZE": "自由尺寸",
    "RBS_CALCULATED_SIZE": "计算尺寸",
    "RBS_SIZE_LOCK": "尺寸锁定",
    "RBS_SEGMENT_DESCRIPTION_PARAM": "管段描述",
    "RBS_PIPE_TYPE_FITTING_LOSS_METHOD_PARAM": "损失方法",
    "RBS_PIPE_TYPE_FITTING_LOSS_TABLE_PARAM": "损失表",
    "RBS_LOSS_COEFFICIENT": "局部阻力系数",
    "RBS_PIPE_PRESSUREDROP_PARAM": "压降",
    "RBS_PRESSURE_DROP": "压降",
    "RBS_PIPE_FRICTION_PARAM": "摩擦",
    "RBS_FRICTION": "摩擦",
    "RBS_PIPE_VELOCITY_PARAM": "速度",
    "RBS_VELOCITY": "速度",
    "RBS_PIPE_FRICTION_FACTOR_PARAM": "摩擦系数",
    "RBS_PIPE_FLOW_STATE_PARAM": "流量状态",
    "RBS_PIPE_RELATIVE_ROUGHNESS_PARAM": "相对粗糙度",
    "RBS_PIPE_REYNOLDS_NUMBER_PARAM": "雷诺数",
    "RBS_REYNOLDSNUMBER_PARAM": "雷诺数",
    "RBS_PIPE_FLOW_PARAM": "流量",
    "RBS_PIPE_ADDITIONAL_FLOW_PARAM": "其他流量",
    "RBS_ADDITIONAL_FLOW": "其他流量",
    "RBS_DUCT_FLOW_PARAM": "风量",
    "RBS_START_LEVEL_PARAM": "参照标高",
    "RBS_START_OFFSET_PARAM": "起点中间高程",
    "RBS_END_OFFSET_PARAM": "端点中间高程",
    "RBS_OFFSET_PARAM": "中间高程",
    "RBS_PIPE_TOP_ELEVATION": "顶部高程",
    "RBS_PIPE_BOTTOM_ELEVATION": "底部高程",
    "RBS_DUCT_TOP_ELEVATION": "顶部高程",
    "RBS_DUCT_BOTTOM_ELEVATION": "底部高程",
    "RBS_PIPE_SLOPE": "坡度",
    "RBS_DUCT_SLOPE": "坡度",
    "RBS_CURVE_HOR_OFFSET_PARAM": "水平对正",
    "RBS_CURVE_VERT_OFFSET_PARAM": "垂直对正",
    "Horizontal Justification": "水平对正",
    "Vertical Justification": "垂直对正",
    "Loss Method": "损失方法",
    "Fluid Temperature": "介质温度",
    "Connection Type": "连接类型",
    "Pipe Type": "管道类型",
    "ELEM_TYPE_PARAM": "类型ID",
    "SYMBOL_ID_PARAM": "类型ID",
    "ELEM_FAMILY_AND_TYPE_PARAM": "族与类型",
    "ELEM_FAMILY_PARAM": "族",
    "ELEM_CATEGORY_PARAM": "类别",
    "ALL_MODEL_MARK": "标记",
    "ALL_MODEL_TYPE_COMMENTS": "类型注释",
    "ALL_MODEL_INSTANCE_COMMENTS": "备注",
    "ALL_MODEL_MANUFACTURER": "制造商",
    "ALL_MODEL_MODEL": "型号",
    "ALL_MODEL_URL": "网址",
    "ALL_MODEL_COST": "成本",
    "ALL_MODEL_DESCRIPTION": "说明",
    "ALL_MODEL_FAMILY_NAME": "族名称",
    "PHASE_CREATED": "创建的阶段",
    "PHASE_DEMOLISHED": "拆除的阶段",
    "LEVEL_PARAM": "标高",
    "DESIGN_OPTION_PARAM": "设计选项",
    "SYMBOL_NAME_PARAM": "类型名称",
    "KEYNOTE_PARAM": "注释记号",
    "HOST_ID_PARAM": "宿主ID",
    "MATERIAL_ID_PARAM": "材质ID",
    "MATERIAL_NAME": "材质名称",
    "FUNCTION_PARAM": "功能",
    "OMNICLASS_CODE": "OmniClass编码",
    "OMNICLASS_DESCRIPTION": "OmniClass说明",
    "MEP_EQUIPMENT_CLASSIFICATION": "设备分类",
    # v3.37.1：实测 B4-通风防排烟 / 修订版室外管线 仍为英文的 RvtIO/引擎字段，
    # 中文名取自 Revit 2020 LabelUtils.GetLabelFor(BuiltInParameter) 官方标签。
    "WALL_ATTR_ROOM_BOUNDING": "房间边界", "WALL_USER_HEIGHT_PARAM": "无连接高度",
    "WALL_HEIGHT_TYPE": "顶部约束", "WALL_KEY_REF_PARAM": "定位线",
    "WALL_BASE_CONSTRAINT": "底部约束", "WALL_CROSS_SECTION": "横截面",
    "WALL_STRUCTURAL_USAGE_PARAM": "结构用途", "WALL_TOP_OFFSET": "顶部偏移",
    "SCHEDULE_LEVEL_PARAM": "标高", "FAMILY_LEVEL_PARAM": "标高",
    "SCHEDULE_TOP_LEVEL_PARAM": "顶部标高", "SCHEDULE_BASE_LEVEL_PARAM": "底部标高",
    "FAMILY_TOP_LEVEL_PARAM": "顶部标高", "FAMILY_BASE_LEVEL_PARAM": "底部标高",
    "CURTAIN_WALL_PANEL_HOST_ID": "主体名称",
    "INSTANCE_HEAD_HEIGHT_PARAM": "顶高度", "INSTANCE_SILL_HEIGHT_PARAM": "底高度",
    "INSTANCE_MOVES_WITH_GRID_PARAM": "随轴网移动",
    "FLOOR_HEIGHTABOVELEVEL_PARAM": "自标高的高度偏移",
    "FLOOR_PARAM_SPAN_DIRECTION": "跨方向", "FLOOR_PARAM_IS_STRUCTURAL": "结构",
    "RBS_HYDRAULIC_DIAMETER_PARAM": "水力直径", "RBS_EQ_DIAMETER_PARAM": "当量直径",
    "RBS_CURVE_HEIGHT_PARAM": "高度", "RBS_CURVE_WIDTH_PARAM": "宽度",
    "RBS_FAMILY_CONTENT_OFFSET_WIDTH": "偏移宽度", "RBS_FAMILY_CONTENT_OFFSET_HEIGHT": "偏移高度",
    "RBS_FAMILY_CONTENT_ANNOTATION_DISPLAY": "使用注释比例",
    "STRUCTURAL_ELEVATION_AT_BOTTOM_SURVEY": "底部高程测量",
    "STRUCTURAL_ELEVATION_AT_TOP_SURVEY": "顶部高程测量",
    "STRUCTURAL_ANALYZES_AS": "分析为",
    "RBS_CTC_TOP_ELEVATION": "顶部高程", "RBS_CTC_BOTTOM_ELEVATION": "底部高程",
    "RBS_CONDUIT_OUTER_DIAM_PARAM": "外径", "RBS_CONDUIT_INNER_DIAM_PARAM": "内径",
    "RBS_CONDUIT_DIAMETER_PARAM": "直径(公称尺寸)",
    "RBS_CABLETRAY_WIDTH_PARAM": "宽度", "RBS_CABLETRAY_HEIGHT_PARAM": "高度",
    "RBS_CABLETRAY_RUNGSPACE": "横档间距",
    # 引擎元素表列名 / RvtIO 旧中文别名 → 统一面板名
    "Base Constraint": "底部约束", "Top Constraint": "顶部约束", "Top Level": "顶部标高",
    "Structural Usage": "结构用途", "Room Bounding": "房间边界",
    "Phase Created": "创建的阶段", "Phase Demolished": "拆除的阶段",
    "Overall Size": "总体大小", "Free Size": "可用大小",
    "Unconnected Height (m)": "未连接高度 (m)", "墙高度参数": "无连接高度",
    "跨度方向": "跨方向",
    "Host Id": "主体名称",
    "Export to IFC": "导出到 IFC", "IfcGUID": "IFC全局ID",
}

# v3.37.1：不再保留英文字段名（用户要求全部中文化）；保留空集合以兼容旧引用
KEEP_ENGLISH = set()


def _value_rank(v):
    """合并同名键时的优先级：空 < 裸数字/Yes-No 布尔 < 带单位/中文文本。"""
    if v is None:
        return 0
    s = str(v).strip()
    if s in ("", "$", "None"):
        return 0
    if s in ("Yes", "No", "True", "False"):
        return 1
    if re.match(r"^-?\d+(?:\.\d+)?$", s):
        return 1
    return 2


def _prefer_value(old, new):
    """同名键冲突：取「更像本地化显示值」的那个，同级取后出现的。"""
    return new if _value_rank(new) >= _value_rank(old) else old


# 少数确定安全的「值」映射。只做全局唯一、无歧义的：
#   · 类别名(Category)、布尔/开关值、来源标注；
#   · 不做 System Classification 等枚举代码（0 在不同参数含义不同，硬编码会串味）。
VALUE_ZH = {
    # 类别（Revit 中文版标准类别名）
    "Walls": "墙", "Columns": "柱", "Floors": "楼板", "Ceilings": "天花板",
    "Roofs": "屋顶", "Doors": "门", "Windows": "窗", "Rooms": "房间",
    "Pipes": "管道", "Pipe Fittings": "管件", "Ducts": "风管",
    "Duct Fittings": "风管管件", "Duct Accessories": "风管附件",
    "Cable Trays": "电缆桥架", "Conduits": "线管", "Sprinklers": "喷淋装置",
    "Plumbing Fixtures": "卫生器具", "Mechanical Equipment": "机械设备",
    "Electrical Equipment": "电气设备", "Lighting Fixtures": "照明设备",
    "Structural Framing": "结构框架", "Structural Foundations": "结构基础",
    "Curtain Panels": "幕墙嵌板", "Curtain Wall Mullions": "幕墙竖梃",
    "Stairs": "楼梯", "Ramps": "坡道", "Railings": "栏杆",
    "Generic Models": "常规模型", "Parking": "停车设施", "Site": "场地",
    # 布尔 / 开关
    "True": "是", "False": "否", "Yes": "是", "No": "否",
    # 面积/体积来源
    "computed (Revit rule)": "计算值（Revit 规则）",
    "measured": "实测值",
}


def translate_value(value):
    """只对确定无歧义的值做中文映射，其余原样返回。"""
    if isinstance(value, str) and value in VALUE_ZH:
        return VALUE_ZH[value]
    return value


def translate_key(name):
    """单个字段名翻译：优先标准映射，其次处理 '(type)' 等后缀。"""
    if name in KEEP_ENGLISH:
        return name
    if name in FIELD_ZH:
        return FIELD_ZH[name]
    # 例如 "公称直径 (type)" → 保留中文部分
    m = re.match(r"^(.+) \((type|Type)\)$", str(name))
    if m and m.group(1) in FIELD_ZH:
        return FIELD_ZH[m.group(1)] + " (类型)"
    return name


def translate_keys(d, translate_values=False):
    """把字典的键翻译为中文；值默认原样，translate_values=True 时翻译无歧义值。"""
    if not isinstance(d, dict):
        return d
    out = {}
    for k, v in d.items():
        nk = translate_key(k)
        nv = translate_value(v) if translate_values else v
        # 避免翻译后键冲突
        if nk in out and nk != k:
            out[f"{k}"] = nv
        else:
            out[nk] = nv
    return out


def translate_glb_fields(outdir):
    """v3.20.0：就地翻译 GLB 内所有 extras 的英文字段名为 Revit 中文叫法。

    覆盖 revit_properties_grouped / revit_properties_zh 两级；技术标识
    （ElementId/GlobalId/IfcClass）按 KEEP_ENGLISH 保留；幂等可重复执行。
    返回改写节点数。无 GLB 或异常时返回 0，不影响主链路。
    """
    import json as _json
    import os as _os
    import struct as _struct

    files = [f for f in _os.listdir(outdir) if f.lower().endswith(".glb")] \
        if _os.path.isdir(outdir) else []
    if not files:
        return 0
    path = _os.path.join(outdir, files[0])
    try:
        with open(path, "rb") as fh:
            head = fh.read(12)
            chunks = []
            while True:
                hdr = fh.read(8)
                if len(hdr) < 8:
                    break
                ln, ct = _struct.unpack("<II", hdr)
                chunks.append([ct, fh.read(ln)])
        ver = _struct.unpack("<I", head[4:8])[0]
        hit = 0
        for ch in chunks:
            if ch[0] != 0x4E4F534A:
                continue
            doc = _json.loads(ch[1].decode("utf-8").rstrip(" \x00"))
            for node in doc.get("nodes", []):
                ex = node.get("extras") or {}
                changed = False
                for holder in ("revit_properties_grouped", "revit_properties_zh"):
                    bag = ex.get(holder)
                    if not isinstance(bag, dict):
                        continue
                    if holder == "revit_properties_grouped":
                        # v3.37.1：节点内全部分组键集合（用于丢弃「其他」组里与
                        # 尺寸标注等已中文化字段重名的原始重复参数，如线管外径）
                        all_keys_by_group = {
                            g: set(f.keys()) for g, f in bag.items() if isinstance(f, dict)}
                        for gname, fields in bag.items():
                            if not isinstance(fields, dict):
                                continue
                            nf = {}
                            for k, v in fields.items():
                                nk = translate_key(k)
                                if nk != k:
                                    changed = True
                                    # 「其他」组里已中文名重复出现在别的分组 → 丢弃原始重复项
                                    if gname == "其他" and any(
                                            nk in ks for g, ks in all_keys_by_group.items() if g != gname):
                                        continue
                                if nk in nf:
                                    nf[nk] = _prefer_value(nf[nk], v)
                                    changed = True
                                else:
                                    nf[nk] = v
                            bag[gname] = nf
                    else:
                        nf = {}
                        for k, v in bag.items():
                            nk = translate_key(k)
                            if nk in nf:
                                nf[nk] = _prefer_value(nf[nk], v)
                                changed = True
                            else:
                                nf[nk] = v
                            if nk != k:
                                changed = True
                        ex[holder] = nf
                # v3.28.4：机械组「系统分类」置顶，其后为系统名称/类型/缩写
                bag = ex.get("revit_properties_grouped")
                if isinstance(bag, dict) and isinstance(bag.get("机械"), dict):
                    mech = bag["机械"]
                    if mech:
                        head = ("系统分类", "系统名称", "系统类型", "系统缩写")
                        ordered = {}
                        for k in head:
                            if k in mech:
                                ordered[k] = mech[k]
                        for k, v in mech.items():
                            if k not in head:
                                ordered[k] = v
                        if list(mech.keys()) != list(ordered.keys()):
                            bag["机械"] = ordered
                            changed = True
                # revit_properties 是英文原名镜像，供 WEB3D 对接，不翻译。
                if changed:
                    node["extras"] = ex
                    hit += 1
            ch[1] = _json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            ch[1] += b" " * ((4 - len(ch[1]) % 4) % 4)
            break
        out = bytearray(b"glTF" + _struct.pack("<II", ver, 12 + sum(8 + len(c[1]) for c in chunks)))
        for ct, pl in chunks:
            out += _struct.pack("<II", len(pl), ct) + pl
        with open(path, "wb") as fh:
            fh.write(out)
        return hit
    except Exception:  # noqa: BLE001
        return 0
