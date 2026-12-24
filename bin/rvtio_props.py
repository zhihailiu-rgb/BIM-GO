"""RvtIO 补充属性：独立 RVT 读取器，补回转换引擎 REFUSED 的 Revit 参数（通用版）。

背景：DDC RVTconverter（rvt-rs 2.0.2）对部分 owner 报
UPSTREAM_OWNER_REFUSED（metadata cumulative work budget），elements.csv /
properties.jsonl / IFC 均无这些字段值。RvtIO 是另一套独立 .NET 实现。

通用设计（v3.24.0 彻底重构，不再依赖任何手写参数 ID 白名单）：
  1) compact JSON：RvtIO 已按 Revit 属性面板分组解析出中文组名/英文名/字段名
     （文字/机械/尺寸标注…），按「组名+字段名」全量取值；共享参数 ID 各项目不同，
     但字段名稳定，因此按名字取值天然通用。
  2) full JSON：RvtIO 的 ParameterDefinitions 给出每个参数 ID 的
     BuiltInParameter 英文名与 StorageType，Elements[].Parameters 给出实际值。
     据此全量遍历所有内置参数，按英文名翻译中文字段名、归入 Revit 原生分组、
     按物理含义做单位换算（ft→mm / ft²→m² / K→°C / rad→° / 枚举代码→中文）。
     任何 Revit 内置参数都能自动覆盖，不再出现"某字段没写进映射表就丢失"。
  3) 两者按 ElementId 合并；apply 只补缺失字段（已知单位错误则纠正）。

依赖：本地 .NET 8 运行时 + RvtIO.Cli.dll（可选，缺失时静默跳过）。
用法：
    from rvtio_props import extract_props, apply_props
    props = extract_props(rvt_path, cache_path)   # {element_id: {组名: {字段: 值}}}
    apply_props(outdir, props)                    # 只补缺失字段，不覆盖引擎已有值
"""

# 作者：刘志海 · lzh11233@163.com
import json
import os
import subprocess
import sys

try:
    from zh_fields import translate_key as _zh_key, KEEP_ENGLISH as _KEEP_EN
except Exception:  # noqa: BLE001
    _zh_key = _KEEP_EN = None


def zh_field(name):
    """字段名翻译：RvtIO 内置参数英文名 → Revit 中文版；技术标识保持英文。"""
    if _zh_key is None:
        return name
    return _zh_key(name)


DOTNET = os.environ.get("BIMGO_RVTIO_DOTNET", r"D:/WorkBuddy/.dotnet/dotnet.exe")
CLI = os.environ.get("BIMGO_RVTIO_CLI",
                     r"D:/WorkBuddy/.rvtio/tools/net8.0/any/RvtIO.Cli.dll")

# RvtIO compact JSON 英文组名 -> Revit 属性面板中文组名
GROUP_MAP = {
    "Text": "文字", "Mechanical": "机械", "Electrical": "电气",
    "Electrical - Loads": "电气-负载", "Constraints": "约束",
    "Dimensions": "尺寸标注", "Identity Data": "标识数据",
    "Materials and Finishes": "材质和装饰", "Structural": "结构",
    "Phasing": "阶段", "Graphics": "图形", "Insulation": "保温",
    "Lining": "内衬", "Energy Analysis": "能量分析",
    "IFC Parameters": "IFC参数", "Calculation Rules": "计算规则",
    "Fire Protection": "消防", "Risers": "立管", "Supports": "支撑",
    "Construction": "构造", "Data": "数据", "Display": "显示",
    "Advanced": "高级", "Other": "其他", "Invalid group": "其他",
    "Visibility": "可见性",
}

# 内置参数英文名 -> Revit 属性面板一级分组（对应 properties.jsonl 的 m_groupElemId）
PARAM_GROUP = {
    # 机械
    "RBS_SYSTEM_NAME_PARAM": "机械", "RBS_PIPING_SYSTEM_TYPE_PARAM": "机械",
    "RBS_DUCT_SYSTEM_TYPE_PARAM": "机械", "RBS_DUCT_PIPE_SYSTEM_ABBREVIATION_PARAM": "机械",
    "RBS_SYSTEM_ABBREVIATION_PARAM": "机械", "RBS_PIPE_SEGMENT_PARAM": "机械",
    "RBS_PIPE_CLASS_PARAM": "机械", "RBS_PIPE_MATERIAL_PARAM": "机械",
    "RBS_PIPE_ROUGHNESS_PARAM": "机械", "RBS_CURVETYPE_ROUGHNESS_PARAM": "机械",
    "RBS_PIPE_FLUID_TEMPERATURE_PARAM": "机械", "RBS_PIPE_FLUID_TYPE_PARAM": "机械",
    "RBS_PIPE_INVERT_ELEVATION": "机械", "RBS_SECTION": "机械",
    "RBS_CURVE_SURFACE_AREA": "机械", "RBS_SEGMENT_DESCRIPTION_PARAM": "机械",
    "RBS_PIPE_TYPE_FITTING_LOSS_METHOD_PARAM": "机械",
    "RBS_PIPE_TYPE_FITTING_LOSS_TABLE_PARAM": "机械",
    "RBS_LOSS_COEFFICIENT": "机械", "RBS_PIPE_FLOW_STATE_PARAM": "机械",
    "RBS_SIZE_LOCK": "机械", "RBS_CURVE_HOR_OFFSET_PARAM": "约束",
    "RBS_CURVE_VERT_OFFSET_PARAM": "约束", "RBS_PIPE_SLOPE": "约束",
    "RBS_DUCT_SLOPE": "约束", "RBS_START_LEVEL_PARAM": "约束",
    "RBS_START_OFFSET_PARAM": "约束", "RBS_END_OFFSET_PARAM": "约束",
    "RBS_OFFSET_PARAM": "约束", "RBS_PIPE_TOP_ELEVATION": "约束",
    "RBS_PIPE_BOTTOM_ELEVATION": "约束", "RBS_DUCT_TOP_ELEVATION": "约束",
    "RBS_DUCT_BOTTOM_ELEVATION": "约束", "RBS_CTC_TOP_ELEVATION": "约束",
    "RBS_CTC_BOTTOM_ELEVATION": "约束",
    # 尺寸标注
    "RBS_PIPE_DIAMETER_PARAM": "尺寸标注", "RBS_CURVE_DIAMETER_PARAM": "尺寸标注",
    "RBS_PIPE_OUTER_DIAMETER": "尺寸标注", "RBS_PIPE_INNER_DIAM_PARAM": "尺寸标注",
    "RBS_HYDRAULIC_DIAMETER_PARAM": "尺寸标注", "RBS_EQ_DIAMETER_PARAM": "尺寸标注",
    "CURVE_ELEM_LENGTH": "尺寸标注", "RBS_REFERENCE_OVERALLSIZE": "尺寸标注",
    "RBS_REFERENCE_FREESIZE": "尺寸标注", "RBS_CALCULATED_SIZE": "尺寸标注",
    "RBS_REFERENCE_INSULATION_THICKNESS": "尺寸标注",
    "RBS_REFERENCE_LINING_THICKNESS": "尺寸标注",
    "RBS_CURVE_HEIGHT_PARAM": "尺寸标注", "RBS_CURVE_WIDTH_PARAM": "尺寸标注",
    # 机械 - 流量
    "RBS_PIPE_PRESSUREDROP_PARAM": "机械-流量", "RBS_PRESSURE_DROP": "机械-流量",
    "RBS_PIPE_FRICTION_PARAM": "机械-流量", "RBS_FRICTION": "机械-流量",
    "RBS_PIPE_VELOCITY_PARAM": "机械-流量", "RBS_VELOCITY": "机械-流量",
    "RBS_PIPE_FRICTION_FACTOR_PARAM": "机械-流量",
    "RBS_PIPE_RELATIVE_ROUGHNESS_PARAM": "机械-流量",
    "RBS_PIPE_REYNOLDS_NUMBER_PARAM": "机械-流量", "RBS_REYNOLDSNUMBER_PARAM": "机械-流量",
    "RBS_PIPE_FLOW_PARAM": "机械-流量", "RBS_PIPE_ADDITIONAL_FLOW_PARAM": "机械-流量",
    "RBS_ADDITIONAL_FLOW": "机械-流量", "RBS_DUCT_FLOW_PARAM": "机械-流量",
    "RBS_VELOCITY_PRESSURE": "机械-流量",
    # 材质和装饰 / 标识数据 / 文字
    "MATERIAL_ID_PARAM": "材质和装饰", "MATERIAL_NAME": "材质和装饰",
    "ELEM_FAMILY_PARAM": "标识数据", "ELEM_FAMILY_AND_TYPE_PARAM": "标识数据",
    "ELEM_TYPE_PARAM": "标识数据", "SYMBOL_ID_PARAM": "标识数据",
    "SYMBOL_NAME_PARAM": "标识数据", "ALL_MODEL_MARK": "标识数据",
    "ALL_MODEL_TYPE_COMMENTS": "标识数据", "ALL_MODEL_INSTANCE_COMMENTS": "标识数据",
    "ALL_MODEL_MANUFACTURER": "标识数据", "ALL_MODEL_MODEL": "标识数据",
    "ALL_MODEL_URL": "标识数据", "ALL_MODEL_COST": "标识数据",
    "ALL_MODEL_DESCRIPTION": "标识数据", "ALL_MODEL_FAMILY_NAME": "标识数据",
    "KEYNOTE_PARAM": "标识数据", "FUNCTION_PARAM": "标识数据",
    "PHASE_CREATED": "阶段", "PHASE_DEMOLISHED": "阶段",
    "LEVEL_PARAM": "约束", "DESIGN_OPTION_PARAM": "文字",
    "OMNICLASS_CODE": "文字", "OMNICLASS_DESCRIPTION": "文字",
}

# 中文字段名 -> 分组（compact JSON 已是中文或英文翻译后的字段）
CN_GROUP = {}
for _en, _g in PARAM_GROUP.items():
    CN_GROUP[zh_field(_en)] = _g
CN_GROUP.update({
    "系统分类": "机械", "系统名称": "机械", "系统类型": "机械", "系统缩写": "机械",
    "管道类型": "机械", "规格/类型": "机械", "材质": "机械", "粗糙度": "机械",
    "介质温度": "机械", "管内底标高": "机械", "剖面": "机械", "面积": "机械",
    "损失方法": "机械", "连接类型": "机械", "管段描述": "机械",
    "水平对正": "约束", "垂直对正": "约束", "参照标高": "约束",
    "顶部高程": "约束", "中间高程": "约束", "底部高程": "约束",
    "起点中间高程": "约束", "端点中间高程": "约束", "坡度": "约束",
    "外径": "尺寸标注", "内径": "尺寸标注", "尺寸": "尺寸标注",
    "直径": "尺寸标注", "长度": "尺寸标注", "整体尺寸": "尺寸标注",
    "面积 (m²)": "尺寸标注", "体积 (m³)": "尺寸标注",
    "专业": "文字", "楼层": "文字", "国标编码": "文字", "连接方式": "文字",
})

# 单位换算规则（按 BuiltInParameter 英文名精确匹配，避免按关键字误伤）
# len: ft→mm；area: ft²→m²；temp: K→°C；angle: rad→°；slope: 比例→%
UNIT_RULES = {
    "RBS_PIPE_ROUGHNESS_PARAM": "len", "RBS_CURVETYPE_ROUGHNESS_PARAM": "len",
    "RBS_PIPE_INVERT_ELEVATION": "len", "RBS_OFFSET_PARAM": "len",
    "RBS_START_OFFSET_PARAM": "len", "RBS_END_OFFSET_PARAM": "len",
    "RBS_PIPE_TOP_ELEVATION": "len", "RBS_PIPE_BOTTOM_ELEVATION": "len",
    "RBS_DUCT_TOP_ELEVATION": "len", "RBS_DUCT_BOTTOM_ELEVATION": "len",
    "RBS_CTC_TOP_ELEVATION": "len", "RBS_CTC_BOTTOM_ELEVATION": "len",
    "RBS_PIPE_DIAMETER_PARAM": "len", "RBS_CURVE_DIAMETER_PARAM": "len",
    "RBS_PIPE_OUTER_DIAMETER": "len", "RBS_PIPE_INNER_DIAM_PARAM": "len",
    "RBS_HYDRAULIC_DIAMETER_PARAM": "len", "RBS_EQ_DIAMETER_PARAM": "len",
    "CURVE_ELEM_LENGTH": "len",
    "RBS_REFERENCE_INSULATION_THICKNESS": "len",
    "RBS_REFERENCE_LINING_THICKNESS": "len",
    "RBS_CURVE_HEIGHT_PARAM": "len", "RBS_CURVE_WIDTH_PARAM": "len",
    "RBS_CURVE_SURFACE_AREA": "area",
    "RBS_PIPE_FLUID_TEMPERATURE_PARAM": "temp",
    "RBS_PIPE_SLOPE": "slope", "RBS_DUCT_SLOPE": "slope",
}

# Revit 固定枚举代码 -> 中文（文本值不在 RVT 语言包中，但枚举语义跨项目固定）
ENUM_RULES = {
    "水平对正": {"0": "中心", "1": "左", "2": "右"},
    "垂直对正": {"0": "中", "1": "底", "2": "顶"},
    "损失方法": {"0": "使用有关类型的定义", "1": "K系数", "2": "Cv系数", "3": "等效长度"},
    "流量状态": {"0": "无流量", "1": "层流", "2": "湍流"},
}

# 这些数值为 0 时仍有意义，其余 0 值跳过以控制 GLB 体积
KEEP_ZERO = {
    "水平对正", "垂直对正", "损失方法", "流量状态", "坡度", "剖面",
    "压降", "摩擦", "速度", "摩擦系数", "流量", "其他流量", "雷诺数",
}

FT_TO_MM = 304.8
FT2_TO_M2 = 0.09290304


def _fmt_num(v):
    """数值格式化：大值保留 1 位小数（匹配 Revit 显示），小值保留足够精度。"""
    if isinstance(v, float) and v != 0 and abs(v) < 0.001:
        return round(v, 8)
    return round(v, 1) if abs(v) >= 1 else round(v, 4)


def _convert(bip, fname, v):
    """按 BuiltInParameter 精确单位规则换算，并对固定枚举做中文映射。"""
    rule = UNIT_RULES.get(bip)
    if rule == "len" and isinstance(v, (int, float)):
        return _fmt_num(v * FT_TO_MM)
    if rule == "area" and isinstance(v, (int, float)):
        return round(v * FT2_TO_M2, 3)
    if rule == "temp" and isinstance(v, (int, float)) and 150 <= v <= 800:
        return f"{round(v - 273.15, 2)} °C"
    if rule == "slope" and isinstance(v, (int, float)):
        return f"{v * 100:.4f}%"   # v3.30.4：匹配 Revit 面板 0.0000% 四位小数格式
    emap = ENUM_RULES.get(fname)
    if emap:
        key = str(int(v)) if isinstance(v, (int, float)) and float(v).is_integer() else str(v)
        return emap.get(key, v)
    return v


def available():
    return os.path.isfile(DOTNET) and os.path.isfile(CLI)


def parse_compact(data):
    """从 RvtIO compact JSON 按「组名+字段名」取全部有值字段（通用，无 ID 依赖）。"""
    collection = ((data.get("data") or {}).get("collection") or [])
    props = {}
    for e in collection:
        eid = str(e.get("object") or "")
        if not eid:
            continue
        pl = e.get("properties") or []
        groups = {}
        for i in range(0, len(pl) - 1, 2):
            raw_group = pl[i]
            if raw_group not in GROUP_MAP:
                continue
            gname = GROUP_MAP[raw_group]
            fields = pl[i + 1]
            if not isinstance(fields, dict):
                continue
            vals = {}
            for k, v in fields.items():
                if v in (None, ""):
                    continue
                nk = zh_field(k)
                vals[nk] = _convert("", nk, v)
            if vals:
                groups.setdefault(gname, {}).update(vals)
        if groups:
            props[eid] = groups
    return props


def parse_full(data):
    """全量解析 full JSON：用 ParameterDefinitions 把每个内置参数翻译/分组/换算。"""
    elements = data.get("Elements") or []
    if not elements:
        return {}
    defs = data.get("ParameterDefinitions") or {}
    by_id = {}
    for e in elements:
        eid = e.get("Id")
        if eid is not None:
            by_id[int(eid)] = e
    props = {}
    for e in elements:
        eid = str(e.get("Id") or "")
        params = e.get("Parameters") or {}
        if not eid or not params:
            continue
        groups = {}
        for pid, v in params.items():
            if v in (None, "", -1):
                continue
            defn = defs.get(str(pid)) or defs.get(pid) or {}
            bip = defn.get("BuiltInParameter")
            if not isinstance(bip, str) or not bip or bip.isdigit():
                continue  # 共享参数无 BuiltInParameter 英文名，由 compact JSON 按名字覆盖
            fname = zh_field(bip)
            gname = PARAM_GROUP.get(bip) or CN_GROUP.get(fname) or "其他"
            stype = defn.get("StorageType")
            if stype == "ElementId" or bip in ("-1140334", "-1140333", "RBS_PIPING_SYSTEM_TYPE_PARAM",
                                               "RBS_DUCT_SYSTEM_TYPE_PARAM"):
                try:
                    ref = by_id.get(int(v))
                except (TypeError, ValueError):
                    ref = None
                if not ref or not ref.get("Name"):
                    continue
                v = ref["Name"]
                if bip in ("RBS_PIPING_SYSTEM_TYPE_PARAM", "RBS_DUCT_SYSTEM_TYPE_PARAM"):
                    fname = "系统类型"
                    gname = "机械"
            else:
                if isinstance(v, (int, float)) and v == 0 and fname not in KEEP_ZERO:
                    continue
                v = _convert(bip, fname, v)
            groups.setdefault(gname, {})[fname] = v
        if groups:
            props[eid] = groups
    return props


def merge_props(compact, full):
    """合并：full 内置参数优先（含原生分组），compact 补共享参数；同名字段不重复落组。"""
    out = {}
    for eid in set(compact) | set(full):
        g = {}
        full_names = set()
        for gname, fields in (full.get(eid) or {}).items():
            g.setdefault(gname, {}).update(fields)
            full_names.update(fields.keys())
        for gname, fields in (compact.get(eid) or {}).items():
            dst = g.setdefault(gname, {})
            for k, v in fields.items():
                if k not in full_names and k not in dst:
                    dst[k] = v
        if g:
            out[eid] = g
    return out


def _run_cli(args, timeout=900):
    """执行 RvtIO CLI，返回 (returncode, stderr_tail)。"""
    try:
        proc = subprocess.run([DOTNET, CLI] + args, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, check=False)
        err = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
        return proc.returncode, err[-2000:]
    except Exception as exc:  # noqa: BLE001
        return -1, str(exc)


def _load_json_safe(path):
    if not os.path.isfile(path) or os.path.getsize(path) < 20:
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return None


def extract_props(rvt_path, cache_path=None, timeout=900):
    """导出 RvtIO compact/full JSON 并解析为 {ElementId: {中文组: {字段: 值}}}。

    cache_path 存在且比 rvt 新时直接复用，避免 repair 链路重复导出（约 2 分钟）。
    v3.24.0：不再静默吞掉 full-json 失败；失败或 0 命中时带 --raise-limits 重试。
    """
    if not available() or not os.path.isfile(rvt_path):
        return {}
    if cache_path and os.path.isfile(cache_path) and \
            os.path.getmtime(cache_path) >= os.path.getmtime(rvt_path):
        try:
            with open(cache_path, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:  # noqa: BLE001
            pass
    out = cache_path or os.path.join(os.path.dirname(rvt_path) or ".", "rvtio_props.json")
    compact_path = out + ".compact.json"
    full_path = out + ".full.json"
    compact, full = {}, {}
    try:
        code, err = _run_cli([rvt_path, "--compact-json", compact_path,
                              "--full-json", full_path], timeout=timeout)
        cdata = _load_json_safe(compact_path)
        fdata = _load_json_safe(full_path)
        if cdata:
            compact = parse_compact(cdata)
        if fdata:
            full = parse_full(fdata)
        if code != 0 or not cdata or not fdata or (not full and compact):
            print(f"[RvtIO] 首轮导出不完整（code={code}, compact={len(compact)}, "
                  f"full={len(full)}），带 --raise-limits 重试：{err[-300:]}", file=sys.stderr)
            rc, rerr = _run_cli([rvt_path, "--full-json", full_path,
                                 "--raise-limits", "--allow-partial"], timeout=timeout)
            fdata2 = _load_json_safe(full_path)
            if fdata2:
                full2 = parse_full(fdata2)
                if len(full2) > len(full):
                    full = full2
            if not cdata:
                rc2, _ = _run_cli([rvt_path, "--compact-json", compact_path,
                                   "--raise-limits", "--allow-partial"], timeout=timeout)
                cdata2 = _load_json_safe(compact_path)
                if cdata2:
                    compact = parse_compact(cdata2)
            if not full and compact:
                print(f"[RvtIO] full-json 仍不可用（code={rc}）：{rerr[-300:]}", file=sys.stderr)
        props = merge_props(compact, full)
        print(f"[RvtIO] 属性覆盖：compact {len(compact)} / full {len(full)} / 合并 {len(props)}",
              file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"[RvtIO] 导出异常：{exc}", file=sys.stderr)
        props = {}
    finally:
        for tmp in (compact_path, full_path):
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except Exception:  # noqa: BLE001
                pass
    if cache_path and props:
        try:
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(props, fh, ensure_ascii=False)
        except Exception:  # noqa: BLE001
            pass
    return props


# 已知单位错误的旧值纠正规则（使缓存重放也能自愈）
def _should_correct(fname, old, new):
    # v3.35.0：引擎未解析的占位符（'$'）/ 空值，一律用 RvtIO 的真实值替换
    #   （例：修订版室外管线 系统类型='$' 挡住 RvtIO 的「设计污水管道」）
    if new in (None, "", "$"):
        return False
    if old is None or (isinstance(old, str) and old.strip() in ("", "$")):
        return True
    if fname == "介质温度" and isinstance(new, str) and new.endswith(" °C"):
        s = str(old).strip()
        try:
            return 150 <= float(s) <= 800
        except ValueError:
            return False
    if fname in ("水平对正", "垂直对正") and str(old) in ("0", "1", "2") and isinstance(new, str):
        return True
    return False


def apply_props(outdir, props):
    """把 RvtIO 属性补进 GLB 节点 extras；只补缺失字段，已知单位错误则纠正。"""
    if not props:
        return 0
    import struct
    total = 0
    for fn in os.listdir(outdir):
        if not fn.lower().endswith(".glb"):
            continue
        path = os.path.join(outdir, fn)
        try:
            with open(path, "rb") as fh:
                data = fh.read()
            if data[:4] != b"glTF":
                continue
            chunks, off = [], 12
            while off + 8 <= len(data):
                length, ctype = struct.unpack("<II", data[off:off + 8])
                chunks.append([ctype, data[off + 8:off + 8 + length]])
                off += 8 + length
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
                    grouped = ex.get("revit_properties_grouped") or {}
                    zh = ex.get("revit_properties_zh") or {}
                    changed = False
                    for gname, fields in src.items():
                        dst = grouped.setdefault(gname, {})
                        for k, v in fields.items():
                            nk = zh_field(k)
                            if nk not in dst or _should_correct(nk, dst[nk], v):
                                dst[nk] = v
                                changed = True
                            if nk not in zh or _should_correct(nk, zh[nk], v):
                                zh[nk] = v
                                changed = True
                            # v3.35.0：同步顶层 mep_*（旧值 '$' / 空时用 RvtIO 真值纠正）
                            if nk == "系统类型" and ex.get("mep_system_type") in (None, "", "$") and v:
                                ex["mep_system_type"] = v
                                changed = True
                            if nk == "系统分类" and ex.get("mep_system_classification") in (None, "") and v:
                                ex["mep_system_classification"] = v
                                changed = True
                            if nk == "系统名称" and ex.get("mep_system") in (None, "") and v:
                                ex["mep_system"] = v
                                changed = True
                    if changed:
                        ex["revit_properties_grouped"] = grouped
                        ex["revit_properties_zh"] = zh
                        node["extras"] = ex
                        total += 1
                raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                raw += b" " * ((4 - len(raw) % 4) % 4)
                ch[1] = raw
                break
            version = struct.unpack("<I", data[4:8])[0]
            out = bytearray(b"glTF" + struct.pack(
                "<II", version, 12 + sum(8 + len(c[1]) for c in chunks)))
            for ctype, payload in chunks:
                out += struct.pack("<II", len(payload), ctype) + payload
            with open(path, "wb") as fh:
                fh.write(out)
        except Exception as exc:  # noqa: BLE001
            print(f"[警告] RvtIO 属性写入失败 {fn}：{exc}", file=sys.stderr)
    return total


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: rvtio_props.py <model.rvt> [cache.json]", file=sys.stderr)
        sys.exit(2)
    p = extract_props(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    print("RvtIO 属性构件数:", len(p))
