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


# v3.24.0：Revit 进程内导出「属性面板全量可见参数」——终极兜底。
# 只要 Revit 打开了对应 RVT 并启动 MCP，即可拿到与属性面板完全一致的值
# （包括 RvtIO/DDC 都读不到的 损失方法、连接类型、管段描述、公式显示值等）。
CSHARP_FULL_EXPORT = r"""
var outPath = parameters.Length > 0 ? parameters[0].ToString() : @"C:\Temp\revit_full_props.json";
Func<string, string> esc = s => (s ?? "").Replace("\\", "\\\\").Replace("\"", "\\\"")
    .Replace("\r", "").Replace("\n", "\\n");
var sb = new System.Text.StringBuilder();
sb.Append("{");
int n = 0;
foreach (Element el in new FilteredElementCollector(document).WhereElementIsNotElementType().ToElements())
{
    var ps = el.GetOrderedParameters();
    if (ps == null || ps.Count == 0) continue;
    var esb = new System.Text.StringBuilder();
    int pn = 0;
    foreach (Parameter p in ps)
    {
        if (p == null || p.Definition == null) continue;
        string nm = p.Definition.Name;
        string val = p.AsValueString();
        if (string.IsNullOrEmpty(nm) || string.IsNullOrEmpty(val)) continue;
        if (esb.Length > 0) esb.Append(",");
        esb.Append("\"").Append(esc(nm)).Append("\":\"").Append(esc(val)).Append("\"");
        pn++;
    }
    // 内置「损失方法」有时不在 GetOrderedParameters 中，按 BuiltInParameter 补取
    try {
        var lm = el.get_Parameter(BuiltInParameter.RBS_PIPE_TYPE_FITTING_LOSS_METHOD_PARAM);
        if (lm != null) {
            string lv = lm.AsValueString();
            if (!string.IsNullOrEmpty(lv) && esb.ToString().IndexOf("\"损失方法\"") < 0) {
                if (esb.Length > 0) esb.Append(",");
                esb.Append("\"损失方法\":\"").Append(esc(lv)).Append("\"");
            }
        }
    } catch {}
    if (pn == 0 && esb.Length == 0) continue;
    if (n > 0) sb.Append(",");
    sb.Append("\"").Append(el.Id.IntegerValue).Append("\":{").Append(esb.ToString()).Append("}");
    n++;
}
sb.Append("}");
System.IO.File.WriteAllText(outPath, sb.ToString(), new System.Text.UTF8Encoding(false));
return "exported full params for " + n + " elements to " + outPath;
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


def apply_full_props_to_glb(outdir, props):
    """把 Revit API 全量可见参数补进 GLB（只补缺失，按 Revit 原生分组归类）。"""
    import struct
    try:
        from rvtio_props import CN_GROUP, _should_correct, zh_field
    except Exception:  # noqa: BLE001
        CN_GROUP, _should_correct, zh_field = {}, lambda *a: False, lambda x: x
    files = sorted(f for f in os.listdir(outdir) if f.lower().endswith(".glb"))
    if not files or not props:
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
            fields = props.get(eid)
            if not fields:
                continue
            g = ex.get("revit_properties_grouped") or {}
            zh = ex.get("revit_properties_zh") or {}
            changed = False
            for k, v in fields.items():
                nk = zh_field(k)
                gname = CN_GROUP.get(nk, "机械")
                dst = g.setdefault(gname, {})
                if nk not in dst or _should_correct(nk, dst[nk], v):
                    dst[nk] = v
                    changed = True
                if nk not in zh or _should_correct(nk, zh[nk], v):
                    zh[nk] = v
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

