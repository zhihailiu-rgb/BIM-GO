"""把转换引擎保存的构件属性注入 GLB 节点 extras。

属性随 GLB 一起走：预览器的「扩展属性」直接可读，下载后的 GLB 也自带属性。
输入源为 RVTconverter 的 properties.jsonl(.gz)，按 owner(=element_id) 关联。
"""
import gzip
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from zh_fields import translate_keys, translate_value
except Exception:  # noqa: BLE001
    translate_keys = translate_value = None

# 常见 Revit 参数中英对照（引擎输出的是内置参数英文名）
ZH = {
    "System Classification": "系统分类", "System Type": "系统类型",
    "System Name": "系统名称", "System Abbreviation": "系统缩写",
    "Diameter": "管径", "Nominal Diameter": "公称直径",
    "Outer Diameter": "外径", "Inner Diameter": "内径",
    "Width": "宽度", "Height": "高度", "Length": "长度", "Thickness": "厚度",
    "Radius": "半径", "Area": "面积", "Volume": "体积", "Slope": "坡度",
    "Elevation": "标高", "Default Elevation": "默认标高",
    "Top Elevation": "顶部标高", "Bottom Elevation": "底部标高",
    "Offset": "偏移", "Top Offset": "顶部偏移", "Base Offset": "底部偏移",
    "Top Extension Distance": "顶部延伸距离", "Base Extension Distance": "底部延伸距离",
    "Unconnected Height": "未连接高度", "Level": "标高",
    "Description": "说明", "Type Comments": "类型注释", "Comments": "备注",
    "Mark": "标记", "Family": "族", "Type": "类型", "Category": "类别",
    "Material": "材质", "Manufacturer": "制造商", "Model": "型号",
    "Flow": "流量", "Velocity": "流速", "Air Flow": "风量",
    "Pressure Drop": "压降", "Angle": "角度",
    "Assembly Code": "装配代码", "Keynote": "注释记号", "URL": "网址",
    "Cost": "成本", "Grade": "等级", "Species": "树种",
    "Connect Type": "连接类型", "Connection Type": "连接类型",
    "Pipe Segment": "管段", "Duct Segment": "风管段",
    "Flow Direction": "流向", "Fixture Units": "卫生器具单位",
    "Loss Method": "损失方法", "K Coefficient": "局部阻力系数",
}
# 长度类参数：引擎以英尺保存，展示时换算为 mm
LENGTH_KEYS = {
    "Diameter", "Nominal Diameter", "Outer Diameter", "Inner Diameter",
    "Width", "Height", "Length", "Thickness", "Radius", "Offset",
    "Top Offset", "Base Offset", "Default Elevation", "Elevation",
    "Top Elevation", "Bottom Elevation", "Top Extension Distance",
    "Base Extension Distance", "Unconnected Height",
}
FT_TO_MM = 304.8
# 角度类（弧度→度）、面积类（ft²→m²，仅无单位标注的 JSONL 源字段）
ANGLE_KEYS = ("角度", "Angle", "跨度方向", "Span Direction", "FLOOR_PARAM_SPAN_DIRECTION")
AREA_KEYS = ("Area", "NetSurfaceArea", "GrossSurfaceArea")   # v3.28.4：不再误伤已带 (m²) 的公制列
# 长度类关键词（无单位标注的族参数，英尺→mm）
LENGTH_HINTS = (
    "直径", "半径", "长度", "宽度", "高度", "外径", "内径", "厚度", "偏移", "端面", "端点", "距离",
    "卡箍", "公称", "管件", "套管", "法兰", "延伸", "中心至", "中心到", "尺寸", "间距", "深度",
    "车位长", "车位宽", "车尾宽", "带宽", "车位线厚", "车位线宽", "中心半径", "长度1", "长度2",
    "井内壁", "井盖",   # v3.36.0：检查井族参数（英尺→mm），井盖内壁由"井盖"覆盖
    # v3.37.0：风管/管件族参数（B4-通风实测，英尺→mm）
    "出口中心", "分支中心", "变径起点", "门框投影", "窗嵌入", "墙高度参数",
    "Diameter", "Radius", "Length", "Width", "Height", "Thickness", "Offset", "Distance",
)
import re as _re
_NUM_RE = _re.compile(r"^-?\d+(\.\d+)?$")
_UNIT_SUFFIX_RE = _re.compile(r"(mm|cm|m²|m³|°C|°|度|%)$")
_METRIC_M2_RE = _re.compile(r"\(m²\)|（m²）|m²")
_METRIC_M3_RE = _re.compile(r"\(m³\)|（m³）|m³")
_METRIC_M_RE = _re.compile(r"\(m\)|（m）")
TEMP_KEYS = ("介质温度", "Fluid Temperature", "Temperature")


def display_value(key, value):
    """单个属性值的单位换算：按列名显式单位优先，幂等。

    v3.28.4 统一口径（修复面积/车位/长度全面错值）：
      1) 列名带 (m²) → 引擎已输出公制 m²，不再乘 0.092903；
      2) 列名带 (m³) → 引擎已输出公制 m³，原样加单位；
      3) 列名带 (m)  → 引擎已输出公制 m，乘 1000 转 mm（不是 304.8）；
      4) 无单位标注的族参数（车位长/车位宽等）→ Revit 内部英尺，乘 304.8；
      5) 已带单位的值直接返回，保证重复运行幂等。
    """
    if value is None or isinstance(value, (dict, list, bool)):
        return value
    s = str(value).strip()
    if s in ("0", "1", "2") and key in ("水平对正", "垂直对正"):
        return {"0": "中心", "1": "左", "2": "右"}[s] if key == "水平对正" else \
               {"0": "中", "1": "底", "2": "顶"}[s]
    if _UNIT_SUFFIX_RE.search(s):
        return value                      # 已带单位，原样
    if not _NUM_RE.match(s):
        return value                      # 非纯数字（如"150-150"），原样
    num = float(s)
    # v3.28.4：显式公制列优先，避免二次换算
    if _METRIC_M2_RE.search(key):
        return str(round(num, 3)) + " m²"
    if _METRIC_M3_RE.search(key):
        return str(round(num, 6)) + " m³"
    if _METRIC_M_RE.search(key):
        return str(round(num * 1000, 1)) + " mm"
    # v3.24.0：Revit 内部温度以开尔文保存（323.15 = 50.00 °C），面板显示摄氏度
    for k in TEMP_KEYS:
        if k in key and 150 <= num <= 800:
            return str(round(num - 273.15, 2)) + " °C"
    for k in ANGLE_KEYS:
        if k in key:
            return str(round(num * 180 / 3.141592653589793, 2)) + "°"
    for k in AREA_KEYS:
        if k in key:
            return str(round(num * 0.092903, 3)) + " m²"
    for k in LENGTH_HINTS:
        if k in key:
            return str(round(num * FT_TO_MM, 1)) + " mm"
    return value


def display_units(props):
    """就地换算属性字典（中文/英文键、扁平/分组均可）到 Revit 显示单位。"""
    if isinstance(props, dict):
        for k in list(props.keys()):
            v = props[k]
            if isinstance(v, dict):
                display_units(v)          # 分组结构：递归
            else:
                props[k] = display_value(k, v)
    return props


def scalar(v):
    if isinstance(v, dict):
        for k in ("number", "text", "integer", "boolean"):
            if k in v:
                return v[k]
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return v


def find_value(fields):
    stack = [fields]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            for k, v in o.items():
                if k.endswith(".m_value"):
                    return scalar(v)
                if isinstance(v, (dict, list)):
                    stack.append(v)
        elif isinstance(o, list):
            stack.extend(o)
    return None


def read_props(path):
    """返回 {element_id: {参数名: 原始值}}，跳过纯数字参数 ID（无语义）。"""
    op = gzip.open if path.lower().endswith(".gz") else open
    props = {}
    with op(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if '"row":"parameter"' not in line and '"row": "parameter"' not in line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            owner = str(d.get("owner") or "")
            label = d.get("builtin_label") or ""
            if not owner or not label:
                continue
            value = find_value(d.get("fields", {}))
            if value is None:
                continue
            props.setdefault(owner, {})[label] = value
    return props


def read_csv(path):
    """从元素表读取属性：列名本身多为中文，值已按公制格式化。"""
    import csv
    props = {}
    skip = {"ElementId", "GlobalId", "UniqueId"}
    with open(path, encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            eid = str(row.get("ElementId") or "").strip()
            if not eid:
                continue
            props[eid] = {k: v for k, v in row.items()
                          if k not in skip and v is not None and str(v).strip() != ""}
    return props


def readable(props, convert=True):
    """可读视图：元素表源翻译字段名为中文（值原样保留）；JSONL 源做对照与换算。"""
    if not convert:
        # 字段名 → Revit 中文版叫法；值仅翻译无歧义项（类别/布尔），
        # 枚举数字代码保持原样，避免不同参数间的 0/1 串味
        if not translate_keys:
            return dict(props)
        out = translate_keys(props)
        if translate_value:
            out = {k: translate_value(v) for k, v in out.items()}
        return out
    out = {}
    for label, value in props.items():
        key = ZH.get(label, label)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if label in LENGTH_KEYS:
                out[key] = f"{round(value * FT_TO_MM, 1)} mm"
                continue
            if label == "Area":
                out[key] = f"{round(value * 0.092903, 3)} m²"
                continue
        out[key] = value
    return out


def split_multiprimitives(doc):
    """把多 primitive 的 mesh 拆成独立 node，使每个子 mesh 都带 extras（v3.5.9）。

    GLTFLoader 加载多 primitive mesh 时会拆成多个 Three.js Mesh，只有第一个
    继承 node.extras（BIM 属性），其余变成 mesh_<idx>_<n> 且无属性。
    这里在 GLB 数据层拆分：每个 primitive 一个 mesh + 一个 node，
    node 复制原 extras 与 transform —— 任何标准 glTF 加载器都得到完整属性。
    几何数据不重复（primitive 仍引用同一 accessor）。
    返回新增 node 数。
    """
    meshes = doc.get("meshes", [])
    nodes = doc.get("nodes", [])
    if not meshes or not nodes:
        return 0
    new_meshes, new_nodes = [], []
    added = 0
    for ni, node in enumerate(nodes):
        mi = node.get("mesh")
        if mi is None or mi >= len(meshes):
            continue
        mesh = meshes[mi]
        prims = mesh.get("primitives", [])
        if len(prims) <= 1:
            continue
        # 第一个 primitive 保留在原 mesh；其余各建新 mesh + 新 node
        mesh["primitives"] = [prims[0]]        # 原 mesh 只留第一个 primitive
        for pi, prim in enumerate(prims[1:], start=1):
            new_mesh = {"primitives": [prim]}
            if mesh.get("name"):
                new_mesh["name"] = mesh["name"]
            if mesh.get("extras"):
                new_mesh["extras"] = mesh["extras"]
            nmi = len(meshes) + len(new_meshes)
            new_meshes.append(new_mesh)
            new_node = dict(node)              # 浅拷贝：extras/transform 共享引用
            new_node["mesh"] = nmi
            new_node["name"] = str(node.get("name") or ("mesh_" + str(mi))) + "_p" + str(pi)
            new_nodes.append(new_node)
            added += 1
    if new_meshes:
        meshes.extend(new_meshes)
    if new_nodes:
        # scene.nodes 加入新 node 索引，保证都被渲染
        base = len(nodes)
        nodes.extend(new_nodes)
        for sc in doc.get("scenes", []):
            sc.setdefault("nodes", []).extend(range(base, base + len(new_nodes)))
    return added


def inject(glb_path, props, convert_units=True):
    """原地改写 GLB：给每个节点 extras 加 revit_properties / revit_properties_zh。"""
    with open(glb_path, "rb") as fh:
        data = fh.read()
    if data[:4] != b"glTF":
        raise ValueError("不是有效的 GLB 文件")
    version, declared = struct.unpack("<II", data[4:12])
    chunks, off = [], 12
    while off + 8 <= len(data):
        length, ctype = struct.unpack("<II", data[off:off + 8])
        chunks.append([ctype, data[off + 8:off + 8 + length]])
        off += 8 + length

    hit = 0
    for ch in chunks:
        if ch[0] != 0x4E4F534A:            # JSON chunk
            continue
        doc = json.loads(ch[1].decode("utf-8").rstrip(" \x00"))
        for node in doc.get("nodes", []):
            extras = node.get("extras") or {}
            eid = str(extras.get("element_id") or "")
            p = props.get(eid)
            if not p:
                continue
            # 单位换算写进 GLB 数据本身（v3.5.8）：WEB3D 直接复用即见正确值
            p_en = display_units(dict(p))
            zh_dict = readable(p, convert_units)
            zh_dict = display_units(zh_dict)
            extras["revit_properties"] = p_en
            extras["revit_properties_zh"] = zh_dict
            node["extras"] = extras
            hit += 1
        # 多 primitive 拆成独立 node，每个都带完整 BIM extras（v3.5.9）
        split_multiprimitives(doc)
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        raw += b" " * ((4 - len(raw) % 4) % 4)
        ch[1] = raw
        break

    total = 12 + sum(8 + len(c[1]) for c in chunks)
    out = bytearray(struct.pack("<III", 0x46546C67, version, total))
    for ctype, payload in chunks:
        out += struct.pack("<II", len(payload), ctype) + payload
    with open(glb_path, "wb") as fh:
        fh.write(out)
    return hit


# 系统分类 → 显示色，取自《BIM建模标准.docx》「模型构件着色要求」配色表（权威）。
# 每个键注释对应标准条目与 RGB。sRGB 0-255。
# Revit_Identity 身份字段：中文键 -> 英文键（写入 revit_properties 时用）
IDENTITY_ZH_TO_EN = {
    "创建的阶段": "Phase Created",
    "类别标识": "Class",
    "类型ID": "Type Id",
    "族名称": "Family Name",
    "类型名称": "Type Name",
    "标高名称": "Level Name",
    "标高ID": "Level Id",
    "类别ID": "Category Id",
    "类别名称": "Category Name",
    "Revit版本": "Revit Version",
    "标高归属方式": "Storey Assignment",
}

SYSTEM_COLORS = {
    # 空调风 / 通风风
    "送风": (100, 100, 255),   # 通风送风风管 RGB(100,100,255)
    "进风": (100, 100, 255),   # 通风送风（进风≈送风）
    "新风": (0, 255, 0),       # 新风风管 RGB(0,255,0)
    "回风": (255, 153, 255),   # 回风风管 RGB(255,153,255)
    "防排烟": (203, 139, 53),  # 排烟风管 RGB(203,139,53)
    "排烟": (203, 139, 53),    # 排烟风管 RGB(203,139,53)
    "排风": (255, 100, 0),     # 通风排风风管 RGB(255,100,0)
    # 给排水
    "给水": (0, 230, 230),     # 给水管 RGB(0,230,230)
    "排水": (140, 173, 212),   # 排水管 RGB(140,173,212)
    "热水": (255, 10, 0),      # 供暖热水供水管 RGB(255,10,0)
    "消防": (255, 0, 0),       # 消防供水管 RGB(255,0,0)
}

# v3.6.4：从《BIM建模标准.docx》着色要求全表（standard_colors.json, 62 条）构建配色，
# 不再只用 12 条简化键。长名优先，短名兜底，与上面的简化键合并（简化键优先，保持既有行为）。
try:
    _std = os.path.join(os.path.dirname(os.path.abspath(__file__)), "standard_colors.json")
    with open(_std, encoding="utf-8") as _fh:
        for _it in json.load(_fh).get("items", []):
            _nm, _rgb = _it.get("name"), _it.get("rgb")
            if _nm and _rgb and len(_rgb) == 3 and _nm not in SYSTEM_COLORS:
                SYSTEM_COLORS[_nm] = tuple(_rgb)
except Exception:  # noqa: BLE001
    pass

# v3.6.4：系统名缩写前缀 → 标准色（用于引擎只给出 W 13 / J 5 这类缩写时着色）。
# 缩写是行业通用命名（W=污/废水，J=给水，Y=雨水，ZP=喷淋，Xs=消火栓…），
# 仅用于"取哪个标准色"，不作为属性写入，避免把推断值伪装成 Revit 原文。
SYSTEM_PREFIX_COLORS = {
    "ZP":  (53, 153, 255),    # 喷淋管
    "Xs":  (255, 0, 0),       # 消火栓→消防供水管
    "XZ":  (255, 0, 0),       # 消防泵/消火栓
    "ZJ":  (255, 153, 0),     # 消防→湿式消防管
    "Jz":  (140, 173, 212),   # 中水/直饮回用→中水管色
    "J":   (0, 230, 230),     # 给水管
    "W":   (153, 153, 0),     # 污水管
    "F":   (153, 51, 51),     # 废水管
    "Y":   (255, 255, 0),     # 雨水管
    "RG":  (255, 10, 0),      # 热水供水管
    "RH":  (235, 1, 15),      # 热水回水管
    "TX":  (100, 100, 255),   # 通风送风
    "LD":  (0, 0, 255),       # 冷凝水管
}
# v3.7.2：近似匹配别名表。实际模型的系统类型命名常与《BIM建模标准》不一致，
# 直接按标准色表关键词匹配会取错色（如"采暖热水供水"命中短键"热水"→供暖红色，
# 而项目约定应为市政高温热水供水管黄色）。这是一张显式的项目约定映射，
# 命中后取整条标准名对应的标准色；只影响颜色，不写入属性、不改系统名。
SYSTEM_ALIASES = {
    "采暖热水回水": "市政高温热水回水管",   # → RGB(255,204,153)
    "采暖热水供水": "市政高温热水供水管",   # → RGB(255,204,51)
}
_ALIAS_KEYS = sorted(SYSTEM_ALIASES.keys(), key=lambda k: -len(k))

# 覆盖顺序：长关键词优先（"防排烟"要先于"排风"匹配）
_COLOR_KEYS = sorted(SYSTEM_COLORS.keys(), key=lambda k: -len(k))
# 前缀按长度降序（Jz 要先于 J 匹配）
_PREFIX_KEYS = sorted(SYSTEM_PREFIX_COLORS.keys(), key=lambda k: -len(k))


def srgb_to_linear(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def system_color(text):
    """按系统名/分类匹配标准色，返回线性 RGB；无匹配返回 None。

    匹配顺序：① 中文/长关键词包含（含标准表 62 条）→ ② 系统名缩写前缀
    （W 13/J 5 这类，仅取色不写属性）。
    """
    if not text:
        return None
    # ①' 近似别名（项目约定）：优先于关键词，避免"采暖热水供水"被短键"热水"取成供暖红
    for alias in _ALIAS_KEYS:
        if alias in text:
            std_name = SYSTEM_ALIASES[alias]
            if std_name in SYSTEM_COLORS:
                r, g, b = SYSTEM_COLORS[std_name]
                return [srgb_to_linear(r), srgb_to_linear(g), srgb_to_linear(b), 1.0]
    for kw in _COLOR_KEYS:
        if kw in text:
            r, g, b = SYSTEM_COLORS[kw]
            return [srgb_to_linear(r), srgb_to_linear(g), srgb_to_linear(b), 1.0]
    # 缩写前缀：形如 "W 13" / "Jz 2"，取首个 token 做前缀匹配
    head = _re.split(r"[\s_/-]", str(text).strip())[0]
    for pre in _PREFIX_KEYS:
        if head == pre or head.upper() == pre.upper():
            r, g, b = SYSTEM_PREFIX_COLORS[pre]
            return [srgb_to_linear(r), srgb_to_linear(g), srgb_to_linear(b), 1.0]
    return None


def _clone_material(doc, src_index, color_lin, cache):
    """克隆材质并设 baseColorFactor；同(原材质,颜色)复用。"""
    key = (src_index, tuple(round(x, 4) for x in color_lin))
    if key in cache:
        return cache[key]
    mats = doc.setdefault("materials", [])
    src = mats[src_index] if src_index < len(mats) else {}
    import copy
    src_name = str(src.get("name", ""))
    # 已是烘焙材质且颜色一致：直接复用，避免 repair 后重复克隆累积
    if src_name.endswith("_sys"):
        pbr = src.get("pbrMetallicRoughness", {})
        cur = pbr.get("baseColorFactor")
        if cur and all(abs(cur[i] - color_lin[i]) < 1e-4 for i in range(min(len(cur), len(color_lin)))):
            cache[key] = src_index
            return src_index
    new = copy.deepcopy(src)
    new["name"] = (src.get("name", "mat") + "_sys")
    pbr = new.setdefault("pbrMetallicRoughness", {})
    pbr["baseColorFactor"] = color_lin
    idx = len(mats)
    mats.append(new)
    cache[key] = idx
    return idx


def inject_systems(glb_path, guid_to_system, guid_to_eid=None, guid_to_meta=None, bake_color=True,
                   identity_map=None):
    """把 IFC 提取的 MEP 系统三字段 + 身份字段写入 GLB 节点 extras。

    guid_to_system: {GlobalId: 系统名称}（来自 ifc_systems.py）。
    guid_to_eid: {GlobalId: element_id}（来自原始 elements.csv），
                 用于把节点 element_id 反查成 GlobalId。
    guid_to_meta: {GlobalId: {name, type, classification}} 系统类型/分类。
    identity_map: {GlobalId: {中文键: 值}} Revit_Identity 身份字段（v3.5.5），
                  对所有构件注入，不依赖系统归属。
    返回命中节点数。
    """
    if not guid_to_system and not identity_map:
        return 0
    guid_to_meta = guid_to_meta or {}
    identity_map = identity_map or {}
    # element_id -> GlobalId 反查表
    eid_to_guid = {}
    if guid_to_eid:
        for g, eid in guid_to_eid.items():
            eid_to_guid[str(eid)] = g
    with open(glb_path, "rb") as fh:
        data = fh.read()
    if data[:4] != b"glTF":
        raise ValueError("不是有效的 GLB 文件")
    version, declared = struct.unpack("<II", data[4:12])
    chunks, off = [], 12
    while off + 8 <= len(data):
        length, ctype = struct.unpack("<II", data[off:off + 8])
        chunks.append([ctype, data[off + 8:off + 8 + length]])
        off += 8 + length
    hit = 0
    for ch in chunks:
        if ch[0] != 0x4E4F534A:
            continue
        doc = json.loads(ch[1].decode("utf-8").rstrip(" \x00"))
        for node in doc.get("nodes", []):
            extras = node.get("extras") or {}
            eid = str(extras.get("element_id") or "")
            rp = extras.get("revit_properties") or {}
            g = extras.get("GlobalId") or rp.get("GlobalId") or eid_to_guid.get(eid)
            # IFC Revit_* 分组属性（v3.5.5）：对所有构件注入，不依赖系统归属。
            # identity_map 结构：{GlobalId: {分组名: {字段: 值}}}，同名字段按分组分别存储。
            groups = identity_map.get(g) if g else None
            if groups:
                zh = extras.get("revit_properties_zh") or {}
                rp = extras.get("revit_properties") or {}
                # 写入分组结构（供属性面板按组展示）
                grouped = extras.get("revit_properties_grouped") or {}
                for gname, fields in groups.items():
                    dst = grouped.setdefault(gname, {})
                    for k, v in fields.items():
                        vv = display_value(k, v)   # 单位换算写进 GLB（v3.5.8）
                        dst[k] = vv
                        # 扁平版也补上（不覆盖 CSV 已有值），兼容旧面板
                        if not zh.get(k):
                            zh[k] = vv
                        en_key = IDENTITY_ZH_TO_EN.get(k, k)
                        if not rp.get(en_key):
                            rp[en_key] = vv
                extras["revit_properties_grouped"] = grouped
                extras["revit_properties_zh"] = zh
                extras["revit_properties"] = rp
                node["extras"] = extras
            sysname = guid_to_system.get(g) if g else None
            if sysname:
                meta = guid_to_meta.get(g, {})
                stype = meta.get("type", "")
                sclass = meta.get("classification", "")
                extras["mep_system"] = sysname
                extras["mep_system_type"] = stype
                extras["mep_system_classification"] = sclass
                # v3.5.12：IFC 系统字段用 IFC 前缀写入，不再覆盖 Revit 原生的
                # 系统名称/系统类型/系统分类（CSV 实例属性里有原值，如"系统类型=喷淋"）。
                # 原生字段按 ParamDef 归入"文字"组，IFC 字段归"转换信息"组，两组并存不重复。
                zh = extras.get("revit_properties_zh") or {}
                rp = extras.get("revit_properties") or {}
                zh["IFC系统名称"] = sysname
                rp["IFC System Name"] = sysname
                if stype:
                    zh["IFC系统类型"] = stype
                    rp["IFC System Type"] = stype
                if sclass:
                    zh["IFC系统分类"] = sclass
                    rp["IFC System Classification"] = sclass
                # v3.14.0：把 IFC 系统对象的真实字段映射到 Revit 属性面板「机械」组。
                # 只写 grouped 的机械组，不写扁平 zh/rp——CSV 中文字组已有同名
                # 「系统类型=喷淋」（真实实例参数），扁平写入会覆盖它造成字段错位。
                grouped = extras.get("revit_properties_grouped") or {}
                mech = grouped.setdefault("机械", {})
                if sysname and not mech.get("系统名称"):
                    mech["系统名称"] = sysname
                if stype and not mech.get("系统类型"):
                    mech["系统类型"] = stype
                head = _re.split(r"[\s_/-]", str(sysname).strip())[0] if sysname else ""
                if head and not mech.get("系统缩写"):
                    mech["系统缩写"] = head
                extras["revit_properties_grouped"] = grouped
                extras["revit_properties_zh"] = zh
                extras["revit_properties"] = rp
                node["extras"] = extras
                hit += 1
                # 颜色烘焙：按系统分类克隆材质并设色（不依赖前端配置，任何查看器都对）
                if bake_color:
                    col = system_color(sclass) or system_color(stype) or system_color(sysname)
                    if col is not None and "mesh" in node:
                        mesh = doc.get("meshes", [])[node["mesh"]] if node["mesh"] < len(doc.get("meshes", [])) else None
                        if mesh:
                            cache = doc.setdefault("_sysMatCache", {})
                            for prim in mesh.get("primitives", []):
                                mi = prim.get("material")
                                if mi is None:
                                    continue
                                prim["material"] = _clone_material(doc, mi, col, cache)
        doc.pop("_sysMatCache", None)  # 临时缓存不写进 GLB
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        raw += b" " * ((4 - len(raw) % 4) % 4)
        ch[1] = raw
        break
    total = 12 + sum(8 + len(c[1]) for c in chunks)
    out = bytearray(struct.pack("<III", 0x46546C67, version, total))
    for ctype, payload in chunks:
        out += struct.pack("<II", len(payload), ctype) + payload
    with open(glb_path, "wb") as fh:
        fh.write(out)
    return hit


def recolor_systems(doc):
    """v3.6.5：按已注入的精确系统类型/分类重新烘焙 GLB 颜色。

    与 inject_systems 的烘焙不同：这里允许覆盖之前的前缀取色（_sys 材质）。
    做法：按 (原始材质, 新颜色) 建新材质；已烘焙的 _sys 材质按颜色分组重映射，
    不产生 _sys_sys 累积。输入/输出都是已解析的 glTF doc（dict）。
    """
    import copy
    mats = doc.get("materials", [])
    cache = {}
    for node in doc.get("nodes", []):
        ex = node.get("extras") or {}
        if not ex.get("element_id"):
            continue
        stype = ex.get("mep_system_type") or ""
        sclass = ex.get("mep_system_classification") or ""
        sysname = ex.get("mep_system") or ""
        col = system_color(sclass) or system_color(stype) or system_color(sysname)
        if col is None or "mesh" not in node:
            continue
        meshes = doc.get("meshes", [])
        if node["mesh"] >= len(meshes):
            continue
        for prim in meshes[node["mesh"]].get("primitives", []):
            mi = prim.get("material")
            if mi is None or mi >= len(mats):
                continue
            key = (mi, tuple(round(x, 4) for x in col))
            if key in cache:
                prim["material"] = cache[key]
                continue
            src = mats[mi]
            new = copy.deepcopy(src)
            new["name"] = (src.get("name", "mat").replace("_sys", "") + "_sys")
            new.setdefault("pbrMetallicRoughness", {})["baseColorFactor"] = col
            prim["material"] = len(mats)
            mats.append(new)
            cache[key] = len(mats) - 1
    doc["materials"] = mats
    return doc


# v3.7.6：交付 GLB 的作者署名——写入 glTF asset，WEB3D 复用时可直接读到是谁做的。
AUTHOR_NAME = "刘志海"
AUTHOR_EMAIL = "lzh11233@163.com"
AUTHOR_ORG = ""  # v3.28.3：公开发布版不写入公司署名
AUTHOR_TAG = f"{AUTHOR_NAME} · {AUTHOR_EMAIL}"


def stamp_author(glb_path):
    """原地给 GLB 的 asset 写入作者/技术支持署名（幂等，不碰几何与节点属性）。"""
    with open(glb_path, "rb") as fh:
        data = fh.read()
    if data[:4] != b"glTF":
        return False
    version, _declared = struct.unpack("<II", data[4:12])
    chunks, off = [], 12
    while off + 8 <= len(data):
        length, ctype = struct.unpack("<II", data[off:off + 8])
        chunks.append([ctype, data[off + 8:off + 8 + length]])
        off += 8 + length
    done = False
    for ch in chunks:
        if ch[0] != 0x4E4F534A:            # JSON chunk
            continue
        doc = json.loads(ch[1].decode("utf-8").rstrip(" \x00"))
        asset = doc.get("asset") or {}
        generator = str(asset.get("generator") or "")
        # 去掉旧署名（若重复注入），保留原生成器名
        for old in (" · 作者:" + AUTHOR_NAME, " | BIM_GO by " + AUTHOR_TAG):
            generator = generator.replace(old, "")
        if "BIM_GO" not in generator:
            generator = (generator + " | BIM_GO by " + AUTHOR_TAG).strip(" |")
        asset["generator"] = generator
        extras = asset.get("extras") or {}
        extras["author"] = AUTHOR_NAME
        extras["authorEmail"] = AUTHOR_EMAIL
        extras.pop("organization", None)   # v3.28.3：不写入/清除旧公司署名
        asset["extras"] = extras
        doc["asset"] = asset
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        raw += b" " * ((4 - len(raw) % 4) % 4)
        ch[1] = raw
        done = True
        break
    if not done:
        return False
    out = bytearray(b"glTF")
    out += struct.pack("<II", version, 12 + sum(8 + len(c[1]) for c in chunks))
    for ctype, payload in chunks:
        out += struct.pack("<II", len(payload), ctype) + payload
    with open(glb_path, "wb") as fh:
        fh.write(out)
    return True


def main():
    if len(sys.argv) != 3:
        print("usage: inject_props.py <model.glb> <elements.csv|properties.jsonl[.gz]>",
              file=sys.stderr)
        sys.exit(2)
    glb, src = sys.argv[1], sys.argv[2]
    is_csv = src.lower().endswith(".csv")
    props = read_csv(src) if is_csv else read_props(src)
    hit = inject(glb, props, convert_units=not is_csv)
    print(f"[属性注入] {len(props)} 个构件属性，命中 {hit} 个 GLB 节点")
    if hit == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
