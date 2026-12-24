"""rvt-rs v0.30.0 兜底引擎：处理 DDC RVTconverter 旧版无法读取的大模型。

背景（2026-12-23）：南京路1号-地上-会所层-12.10.rvt（244MB / Revit 2020）在
DDC RVTconverter.exe（rvt-rs 2.0.2, commit 905d50d）下报
`Conversion failed: scalar count/depth budget`，3492 个分页 gzip 成员校验失败，
核心 /Formats/Latest 无法解析。而同源码最新 rvt-rs v0.30.0 可完整解析
（3835 类 / 11079 字段 / 0 未读流），rvt-gltf 成功导出 21215 个构件。

职责：
  1) 调用 rvt-gltf.exe --large-model 生成 GLB；
  2) 适配节点 extras：v0.30.0 节点名格式为「族:类型:ElementId」，提取末尾
     ElementId 写入 extras.element_id，供 BIM_GO 现有注入链路使用；
  3) 可选调用 rvt-ifc.exe 生成 IFC4（供系统归属/着色）。

依赖：D:/WorkBuddy/.rvt-rs-v030/rvt-rs-v0.30.0-x86_64-pc-windows-msvc/（可选，
缺失时 available() 返回 False）。
"""

import json
import os
import re
import struct
import subprocess

BINDIR = os.environ.get("BIMGO_RVTRS_BIN",
                        r"D:/WorkBuddy/.rvt-rs-v030/rvt-rs-v0.30.0-x86_64-pc-windows-msvc")
GLTF_EXE = os.path.join(BINDIR, "rvt-gltf.exe")
IFC_EXE = os.path.join(BINDIR, "rvt-ifc.exe")

# 节点名末尾 ElementId（Revit 内部 ID 通常 5~8 位整数）
_EID_RE = re.compile(r":(\d{4,9})$")


def available():
    return os.path.isfile(GLTF_EXE)


def adapt_glb(glb_path):
    """把 v0.30.0 GLB 的节点 ElementId 写入 extras，返回补齐节点数。"""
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
            if ex.get("element_id"):
                continue
            m = _EID_RE.search(node.get("name") or "")
            if not m:
                continue
            ex["element_id"] = m.group(1)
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


def convert(src, outdir, name, with_ifc=True, timeout=3600):
    """用 rvt-rs v0.30.0 转码，产物落在 outdir，返回与 DDC 兼容的结果字典。"""
    if not available():
        return None
    os.makedirs(outdir, exist_ok=True)
    stem = os.path.splitext(name)[0]
    glb = os.path.join(outdir, stem + ".glb")
    # 不加 --saved-meshes：Revit 2020 默认用 record body，避免 GLB 从 32MB 膨胀到 1GB
    cmd = [GLTF_EXE, src, "-o", glb, "--verbose", "--large-model"]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout,
                          creationflags=0x08000000)
    if proc.returncode != 0 or not os.path.isfile(glb):
        return {"ok": False, "error": "rvt-rs v0.30.0 兜底转换失败",
                "log": (proc.stdout or "") + (proc.stderr or "")}
    hits = adapt_glb(glb)
    ifc = os.path.join(outdir, stem + ".ifc")
    if with_ifc and os.path.isfile(IFC_EXE):
        try:
            subprocess.run([IFC_EXE, src, "-o", ifc, "--large-model"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout,
                           creationflags=0x08000000)
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "engine": "rvt-rs-v0.30.0", "glb": glb,
            "element_id_nodes": hits, "ifc": ifc if os.path.isfile(ifc) else None,
            "stats": {"elements": hits}, "log": (proc.stdout or "") + (proc.stderr or "")}


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 3:
        print("usage: rvt_fallback.py <model.rvt> <outdir> [name]")
        sys.exit(2)
    p, d = sys.argv[1], sys.argv[2]
    n = sys.argv[3] if len(sys.argv) > 3 else os.path.basename(p)
    print(json.dumps(convert(p, d, n), ensure_ascii=False, indent=1))
