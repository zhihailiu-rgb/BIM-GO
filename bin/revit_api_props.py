"""Revit API 补数通道（通过 mcp-servers-for-revit 插件的 8080 TCP 服务）。

用途：读取 Revit 原生 API 的 MEPSystemType.SystemClassification（系统分类）——
这是 RvtIO / IFC / DDC 引擎都拿不到、Revit 属性面板才显示的内部枚举。按 ElementId
导出 JSON，供 BIM_GO 转码链路注入 GLB。

实测：系统类型 1356527「雨水」的枚举是 Sanitary（中文「卫生设备」）。

环境修复记录：Revit 2020 的 Roslyn 动态编译曾因 System.Runtime.CompilerServices.Unsafe
版本冲突报 PerTypeValues`1 类型初始化异常；已在 Revit.exe.config 加 bindingRedirect
(0.0.0.0-6.0.0.0 → 6.0.0.0) 并把 Immutable/Metadata 换成 net462 版解决。

依赖：本机 Revit 2020 + 已安装的 mcp-servers-for-revit 插件，且在 Revit 功能区
点击过「Revit MCP Switch」启动服务（TCP 127.0.0.1:8080）。缺失时静默跳过。

协议：纯 TCP JSON-RPC 2.0，方法 send_code_to_revit，参数
{"code": "...", "parameters": [], "transactionMode": "none"}。
"""

import json
import os
import socket
import time

HOST = "127.0.0.1"
PORT = 8080
TIMEOUT = 300  # 大模型遍历可能需要几分钟

# Revit MEPSystemClassification 枚举 -> 中文（Revit 中文属性面板口径）。
# 这是 Revit 固定枚举，跨项目通用，不是按模型猜测。
CLASS_CN = {
    "Sanitary": "卫生设备",
    "SanitaryEquipment": "卫生设备",
    "DomesticColdWater": "家用冷水",     # Revit 中文「系统分类」枚举（不是系统类型「给水」）
    "DomesticHotWater": "家用热水",
    "FireProtectWet": "湿式消防系统",
    "FireProtectDry": "干式消防系统",
    "FireProtectPreaction": "预作用消防系统",
    "FireProtectOther": "其他消防系统",
    "SupplyHydronic": "循环供水",
    "ReturnHydronic": "循环回水",
    "SupplyAir": "送风",
    "ReturnAir": "回风",
    "ExhaustAir": "排风",
    "Vent": "通气管",
    "OtherPipe": "其他",
}

# 在 Revit 进程内执行的 C#：按 ElementId 导出系统分类与全部可见参数。
# 模板已 using System / Linq / Autodesk.Revit.DB / Autodesk.Revit.UI / Generic。
CSHARP_EXPORT = r"""
var outPath = parameters.Length > 0 ? parameters[0].ToString() : @"C:\Temp\revit_api_props.json";
// 系统类型 ElementId -> 系统分类枚举英文名（Sanitary / FireProtectWet / SupplyAir ...）
var typeCls = new Dictionary<int, string>();
foreach (MEPSystemType t in new FilteredElementCollector(document).OfClass(typeof(MEPSystemType)).Cast<MEPSystemType>())
{
    try { typeCls[t.Id.IntegerValue] = t.SystemClassification.ToString(); } catch {}
}
// 手写 JSON（避开 Newtonsoft 版本冲突）：elementId -> 分类枚举名|系统类型名
var sb = new System.Text.StringBuilder();
sb.Append("{");
int n = 0;
foreach (Element el in new FilteredElementCollector(document).WhereElementIsNotElementType().ToElements())
{
    int tid = -1;
    string tname = "";
    try {
        var p = el.get_Parameter(BuiltInParameter.RBS_PIPING_SYSTEM_TYPE_PARAM);
        if (p != null) { var id = p.AsElementId(); if (id != null && id.IntegerValue > 0) tid = id.IntegerValue; }
    } catch {}
    if (tid < 0) {
        try {
            var p2 = el.get_Parameter(BuiltInParameter.RBS_DUCT_SYSTEM_TYPE_PARAM);
            if (p2 != null) { var id2 = p2.AsElementId(); if (id2 != null && id2.IntegerValue > 0) tid = id2.IntegerValue; }
        } catch {}
    }
    if (tid < 0 || !typeCls.ContainsKey(tid)) continue;
    try { var te = document.GetElement(new ElementId(tid)); if (te != null) tname = te.Name ?? ""; } catch {}
    sb.Append("\"").Append(el.Id.IntegerValue).Append("\":\"").Append(typeCls[tid]).Append("|").Append(tname).Append("\",");
    n++;
}
if (n > 0) sb.Length--;
sb.Append("}");
System.IO.File.WriteAllText(outPath, sb.ToString(), System.Text.Encoding.UTF8);
return "exported " + n + " elements to " + outPath;
"""


# v3.36.0：Revit 进程内导出「属性面板全量可见参数」——终极兜底。
#   v2 改造（对照 Revit API 与 GLB 的差异实验）：
#   1) 遍历 el.Parameters（全部参数）而非 GetOrderedParameters：旧逻辑漏了
#      不会在 AsValueString 显示的计算/字符串参数（系统分类、系统名称、系统缩写、
#      连接类型…）；
#   2) 取值 AsValueString() → 空则 AsString()（系统分类/系统名称/系统缩写/连接类型
#      都是 StorageType=String 但 AsValueString 返回 ""）；再空则 AsElementId→元素名；
#   3) 同名字段去重；输出带 __groups__（ParameterGroup 枚举 → 中文分组）供分组归类。
CSHARP_FULL_EXPORT = r"""
var outPath = parameters.Length > 0 ? parameters[0].ToString() : @"C:\Temp\revit_full_props.json";
Func<string, string> esc = s => (s ?? "").Replace("\\", "\\\\").Replace("\"", "\\\"")
    .Replace("\r", "").Replace("\n", "\\n");
Func<BuiltInParameterGroup, string> gcn = g => {
    string s = g.ToString();
    if (s == "PG_CONSTRAINTS") return "约束";
    if (s == "PG_MECHANICAL") return "机械";
    if (s == "PG_MECHANICAL_AIRFLOW" || s == "PG_MECHANICAL_PIPE") return "机械-流量";
    if (s == "PG_GEOMETRY") return "尺寸标注";
    if (s == "PG_IDENTITY_DATA") return "标识数据";
    if (s == "PG_PHASING") return "阶段";
    if (s == "PG_INSULATION") return "保温";
    if (s == "PG_TEXT") return "文字";
    if (s == "PG_MATERIALS") return "材质和装饰";
    if (s == "PG_GRAPHICS" || s == "PG_GENERAL") return "图形";
    return "其他";
};
var groups = new Dictionary<string, string>();
var body = new System.Text.StringBuilder();
int n = 0;
foreach (Element el in new FilteredElementCollector(document).WhereElementIsNotElementType().ToElements())
{
    var ps = el.Parameters;
    if (ps == null || ps.Size == 0) continue;
    var seen = new HashSet<string>();
    var esb = new System.Text.StringBuilder();
    foreach (Parameter p in ps)
    {
        if (p == null || p.Definition == null) continue;
        string nm = p.Definition.Name;
        if (string.IsNullOrEmpty(nm) || seen.Contains(nm)) continue;
        string v = "";
        try { v = p.AsValueString(); } catch {}
        if (string.IsNullOrEmpty(v)) { try { v = p.AsString(); } catch {} }
        if (string.IsNullOrEmpty(v)) {
            try {
                var e2 = p.AsElementId();
                if (e2 != null && e2.IntegerValue > 0) {
                    var ee = document.GetElement(e2);
                    if (ee != null) v = ee.Name ?? "";
                }
            } catch {}
        }
        if (string.IsNullOrEmpty(v) || v == "<无>") continue;
        seen.Add(nm);
        string gg = "";
        try { gg = gcn(p.Definition.ParameterGroup); } catch { gg = "其他"; }
        groups[nm] = gg;
        if (esb.Length > 0) esb.Append(",");
        esb.Append("\"").Append(esc(nm)).Append("\":\"").Append(esc(v)).Append("\"");
    }
    if (esb.Length == 0) continue;
    if (n > 0) body.Append(",");
    body.Append("\"").Append(el.Id.IntegerValue).Append("\":{").Append(esb.ToString()).Append("}");
    n++;
}
var gsb = new System.Text.StringBuilder();
int gi = 0;
foreach (var kv in groups)
{
    if (gi++ > 0) gsb.Append(",");
    gsb.Append("\"").Append(esc(kv.Key)).Append("\":\"").Append(esc(kv.Value)).Append("\"");
}
var full = "{\"__groups__\":{" + gsb.ToString() + "},\"data\":{" + body.ToString() + "}}";
System.IO.File.WriteAllText(outPath, full, new System.Text.UTF8Encoding(false));
return "exported v2 params for " + n + " elements to " + outPath + " bytes=" + full.Length;
"""


def available(timeout=1.5):
    """8080 服务是否在线。"""
    try:
        with socket.create_connection((HOST, PORT), timeout=timeout):
            return True
    except OSError:
        return False


def call(method, params=None, timeout=TIMEOUT):
    """发送 JSON-RPC 请求并等待完整响应。"""
    req = {
        "jsonrpc": "2.0",
        "method": method,
        "params": params or {},
        "id": str(int(time.time() * 1000)),
    }
    with socket.create_connection((HOST, PORT), timeout=10) as s:
        s.settimeout(timeout)
        s.sendall(json.dumps(req, ensure_ascii=False).encode("utf-8"))
        chunks = []
        while True:
            buf = s.recv(1 << 20)
            if not buf:
                break
            chunks.append(buf)
            raw = b"".join(chunks).decode("utf-8", "replace").strip()
            try:
                return json.loads(raw)
            except ValueError:
                continue
    raise RuntimeError("Revit MCP 服务无响应")


def export_props(out_path, timeout=TIMEOUT):
    """通过 Revit API 导出当前打开模型的系统分类到 out_path。

    返回 {elementId: {"system_classification": 中文, "系统类型": 类型名}}。
    """
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    out_path = os.path.abspath(out_path)
    resp = call("send_code_to_revit", {
        "code": CSHARP_EXPORT,
        "parameters": [out_path],
        "transactionMode": "none",
    }, timeout=timeout)
    if resp.get("error"):
        raise RuntimeError(str(resp["error"]))
    if not os.path.isfile(out_path):
        raise RuntimeError("Revit 未写出属性文件：" + str(resp))
    with open(out_path, encoding="utf-8-sig") as fh:
        raw = json.load(fh)
    props = {}
    for eid, value in raw.items():
        enum_name, _, type_name = value.partition("|")
        props[eid] = {
            "system_classification": CLASS_CN.get(enum_name, enum_name),
            "系统类型": type_name,
        }
    return props


def export_full_props(out_path, timeout=TIMEOUT):
    """通过 Revit API 导出当前打开模型的全部可见参数（与属性面板一致）。"""
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    out_path = os.path.abspath(out_path)
    resp = call("send_code_to_revit", {
        "code": CSHARP_FULL_EXPORT,
        "parameters": [out_path],
        "transactionMode": "none",
    }, timeout=timeout)
    if resp.get("error"):
        raise RuntimeError(str(resp["error"]))
    if not os.path.isfile(out_path):
        raise RuntimeError("Revit 未写出全量参数文件：" + str(resp))
    with open(out_path, encoding="utf-8-sig") as fh:
        return json.load(fh)


def current_document(timeout=30):
    """读 Revit 当前打开文档的标题与路径（用于校验是否与待转码 RVT 同一模型）。"""
    try:
        code = ('return document.Title + "\\n" + (document.PathName ?? "");')
        resp = call("send_code_to_revit", {"code": code, "parameters": [], "transactionMode": "none"},
                    timeout=timeout)
        if resp.get("error"):
            return None
        raw = (resp.get("result") or {}).get("result")
        if not raw:
            return None
        try:
            raw = json.loads(raw)
        except Exception:  # noqa: BLE001
            pass
        lines = str(raw).split("\n")
        return {"title": lines[0].strip() if lines else "",
                "path": lines[1].strip() if len(lines) > 1 else ""}
    except Exception:  # noqa: BLE001
        return None


_NUM_U_RE = None


def _num_unit(v):
    global _NUM_U_RE
    import re
    if _NUM_U_RE is None:
        _NUM_U_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*(.*?)\s*$")
    m = _NUM_U_RE.match(str(v or ""))
    if not m:
        return None
    return float(m.group(1)), (m.group(2) or "").strip()


def _has_cjk(s):
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(s or ""))


def _full_override(nk, old, new):
    """v3.36.0/v3.37.0：全量通道对已有值的纠正判定（实验对照 Revit API 得出）。

    1) 英文类别/族 → 中文（引擎出 Pipe Fittings / Pipe Types，Revit 面板为 管件/管道类型）；
    2) 使用注释比例 0/1 → 是/否；任意布尔字段 Yes/No/True/False/0/1 → 是/否；
    3) 系统归属四字段（系统名称/分类/类型/缩写）以 Revit API 实时值为准——RVT 保存的
       属性可能是陈旧值（B4-通风 3733442 保存为「机械 排风 1」，实时属于「机械 防排烟系统 1」）；
    4) 管件「公称直径/角度」实例值缺失时引擎写的是类型默认值 → 数值偏差 >2% 以 API 为准；
    5) 通用单位/量级校验：旧值为无单位裸数字、API 为带单位显示串且换算吻合
       （英尺→mm：×304.8；米→mm：×1000；弧度→度：×180/π；比例→%：×100）→ 采用 API 值
       （例：B4-通风管件族参数 出口中心B2 9.8425 → 3000 mm）。
    """
    olds = str(old or "").strip()
    news = str(new or "").strip()
    if not news or olds == news:
        return False
    if olds in ("", "$"):
        return True
    # v3.37.0：布尔值是/否（引擎/RvtIO 写 Yes/No/True/False/0/1）
    if news in ("是", "否") and olds in ("Yes", "No", "True", "False", "0", "1"):
        return True
    # v3.37.1：枚举代码（纯整数）→ API 本地化文本标签（结构用途 0 → 非承重、定位线 2 → 面层面: 外部）
    if olds.lstrip("-").isdigit() and _num_unit(news) is None:
        return True
    # v3.37.0：系统归属以 Revit API 实时值为准（RVT 保存值可能陈旧）
    if nk in ("系统名称", "系统分类", "系统类型", "系统缩写") and news != olds:
        return True
    # 类别/族/族与类型：Revit API 是最新族名与中文类别（引擎值可能是英文或类型名）
    if nk in ("类别", "族") and _has_cjk(news) and news != olds:
        return True
    if nk == "族与类型" and ":" in news and news != olds:
        return True
    if nk == "使用注释比例" and olds in ("0", "1") and news in ("是", "否"):
        return True
    if nk in ("公称直径", "角度"):
        a, b = _num_unit(olds), _num_unit(news)
        if a and b:
            na, ua = a
            nb, ub = b
            if (ua == ub or not ua or not ub) and abs(na - nb) > max(abs(nb) * 0.02, 0.5):
                return True
    # v3.37.0：通用单位/量级校验（无单位裸数字 → API 带单位显示串）
    a, b = _num_unit(olds), _num_unit(news)
    if a and b:
        na, ua = a
        nb, ub = b
        if not ua and ub:
            cands = []
            if ub.startswith("mm") or ub.startswith("m"):
                cands += [na * 304.8, na * 1000.0]
            if ub.startswith("°") or ub.startswith("度"):
                cands.append(na * 180 / 3.141592653589793)
            if ub == "%":
                cands.append(na * 100.0)
            for c in cands:
                if abs(c - nb) <= max(0.6, abs(nb) * 0.01):
                    return True
    return False


def _find_group(g, nk):
    for gn, fs in g.items():
        if isinstance(fs, dict) and nk in fs:
            return gn
    return None


def apply_full_props_to_glb(outdir, props):
    """v3.36.0：把 Revit API 全量可见参数补进 GLB。

    - 缺的补齐（含 系统分类/系统名称/系统缩写/连接类型/隔热层厚度/损失方法…）；
    - 占位符 '$'/空 与已知错值用 _full_override 纠正；
    - 新格式 props = {"__groups__": {字段: 分组}, "data": {eid: {...}}}，按 Revit
      ParameterGroup 归类；也兼容旧的扁平 {eid: {...}} 格式。
    """
    import struct
    try:
        from rvtio_props import CN_GROUP, _should_correct, zh_field
    except Exception:  # noqa: BLE001
        CN_GROUP, _should_correct, zh_field = {}, lambda *a: False, lambda x: x
    if not props:
        return 0
    if isinstance(props, dict) and ("__groups__" in props or "data" in props):
        groups = props.get("__groups__") or {}
        data = props.get("data") or {}
    else:
        groups, data = {}, props
    files = sorted(f for f in os.listdir(outdir) if f.lower().endswith(".glb"))
    if not files:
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
            fields = data.get(eid)
            if not fields:
                continue
            g = ex.get("revit_properties_grouped") or {}
            zh = ex.get("revit_properties_zh") or {}
            changed = False
            for k, v in fields.items():
                nk = zh_field(k)
                # v3.36.0：若字段已存在于某分组，就地更新（多组重复出现则同步全部）；
                # 否则按 API ParameterGroup（或 CN_GROUP）归入对应中文分组。
                dsts = [fs for fs in g.values() if isinstance(fs, dict) and nk in fs]
                if not dsts:
                    gname = CN_GROUP.get(nk) or groups.get(k) or "其他"
                    dsts = [g.setdefault(gname, {})]
                for dst in dsts:
                    if nk not in dst or _should_correct(nk, dst[nk], v) or _full_override(nk, dst[nk], v):
                        dst[nk] = v
                        changed = True
                if nk not in zh or _should_correct(nk, zh[nk], v) or _full_override(nk, zh[nk], v):
                    zh[nk] = v
                    changed = True
                # v3.37.0：顶层 mep_* 同步——空/'$' 或已被 API 覆盖（陈旧值纠正）时更新
                top_key = {"系统类型": "mep_system_type",
                           "系统分类": "mep_system_classification",
                           "系统名称": "mep_system"}.get(nk)
                if top_key and v:
                    cur = ex.get(top_key)
                    if cur in (None, "", "$") or _full_override(nk, cur, v):
                        ex[top_key] = v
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


def apply_to_glb(outdir, props):
    """把系统分类写入 GLB 机械组/index/扁平镜像（只补缺失，不覆盖已有值）。"""
    import struct
    files = sorted(f for f in os.listdir(outdir) if f.lower().endswith(".glb"))
    if not files or not props:
        return 0
    glb = os.path.join(outdir, files[0])
    with open(glb, "rb") as fh:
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
            cls = src.get("system_classification")
            if not cls:
                continue
            g = ex.get("revit_properties_grouped") or {}
            mech = g.setdefault("机械", {})
            zh = ex.get("revit_properties_zh") or {}
            changed = False
            if not mech.get("系统分类"):
                mech["系统分类"] = cls
                changed = True
            if not zh.get("系统分类"):
                zh["系统分类"] = cls
                changed = True
            if not ex.get("mep_system_classification"):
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
    with open(glb, "wb") as fh:
        fh.write(out)
    return hit


if __name__ == "__main__":
    import sys
    dest = sys.argv[1] if len(sys.argv) > 1 else "revit_api_props.json"
    print("service online:", available())
    if available():
        data = export_props(dest)
        print("elements:", len(data))
        print("4773292:", json.dumps(data.get("4773292"), ensure_ascii=False))

