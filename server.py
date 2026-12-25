"""Local offline RVT -> GLB server.

Serves the static UI and runs the bundled DDC RVTconverter.exe on request.
Binds to 127.0.0.1 only; nothing leaves the machine.

Usage: python server.py [--port 8765] [--open]
"""

# 作者：刘志海 · lzh11233@163.com
import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(ROOT, "web")
PREVIEW = os.path.join(ROOT, "preview")   # GLB 预览器（转换完成后直接打开）
BIN = os.path.join(ROOT, "bin")
EXE = os.path.join(BIN, "cli", "RVTconverter.exe")
PREVIEW_MIME = {
    ".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8",
    ".wasm": "application/wasm", ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".webp": "image/webp",
    ".glb": "model/gltf-binary", ".gltf": "model/gltf+json",
}
sys.path.insert(0, BIN)
try:
    from repair_slab import repair as repair_glb
except Exception:  # noqa: BLE001
    repair_glb = None
try:
    from inject_props import inject as inject_glb_props, read_csv as read_prop_csv, stamp_author as stamp_glb_author
except Exception:  # noqa: BLE001
    inject_glb_props = read_prop_csv = stamp_glb_author = None
try:
    from optimize_glb import optimize as optimize_glb, PRESETS as OPT_PRESETS
except Exception:  # noqa: BLE001
    optimize_glb = None
    OPT_PRESETS = {}
try:
    from ifc_systems import parse_ifc as ifc_parse_systems
    from ifc_systems import parse_ifc_identity as ifc_parse_identity
    from inject_props import inject_systems as inject_glb_systems
except Exception:  # noqa: BLE001
    ifc_parse_systems = inject_glb_systems = ifc_parse_identity = None
try:
    from param_groups import parse_param_groups as parse_param_groups_fn
    from param_groups import split_by_groups as split_by_groups_fn
except Exception:  # noqa: BLE001
    parse_param_groups_fn = split_by_groups_fn = None
try:
    # v3.15.0：RvtIO 独立读取器，补回引擎 UPSTREAM_OWNER_REFUSED 的属性
    from rvtio_props import extract_props as rvtio_extract, apply_props as rvtio_apply
except Exception:  # noqa: BLE001
    rvtio_extract = rvtio_apply = None
try:
    # v3.23.0：rvt-rs v0.30.0 兜底引擎（DDC 旧版 scalar count/depth budget 失败时启用）
    from rvt_fallback import available as rvt_fb_available, convert as rvt_fb_convert
except Exception:  # noqa: BLE001
    rvt_fb_available = rvt_fb_convert = None
try:
    # v3.20.0：字段名中文化（Pipe Segment → 管段），就地覆盖 GLB 已存在的英文字段
    from zh_fields import translate_glb_fields as zh_translate_glb
except Exception:  # noqa: BLE001
    zh_translate_glb = None
try:
    # v3.19.0：Revit API 补数（系统分类）——需本机 Revit 2020 + MCP 插件 8080 在线；
    # 缺失时静默跳过，不影响 RvtIO / 引擎链路。
    from revit_api_props import (available as revit_api_available, export_props as revit_api_export,
                                 apply_to_glb as revit_api_apply,
                                 export_full_props as revit_api_full_export,
                                 apply_full_props_to_glb as revit_api_full_apply,
                                 current_document as revit_api_current_doc)
except Exception:  # noqa: BLE001
    revit_api_available = revit_api_export = revit_api_apply = revit_api_full_export = revit_api_full_apply = None
    revit_api_current_doc = None


def _revit_doc_matches(src):
    """v3.36.0：Revit 当前打开的文档是否就是本次转码的 RVT，避免把别的模型属性注入。

    上传文件在作业目录里被保存为 model.rvt，不能只比文件名：
      1) 文件名相同 → True；
      2) 否则比内容 SHA256（Revit 文档路径指向原始 RVT）→ 同内容也 True。
    """
    try:
        if not (revit_api_current_doc and src and os.path.isfile(src)):
            return False
        info = revit_api_current_doc()
        if not info:
            return False
        rp = info.get("path") or ""
        if rp:
            if os.path.basename(rp).lower() == os.path.basename(src).lower():
                return True
            if os.path.isfile(rp):
                try:
                    return file_sha256(rp) == file_sha256(src)
                except Exception:  # noqa: BLE001
                    return False
            return False
        t = info.get("title") or ""
        return bool(t) and t.lower() == os.path.splitext(os.path.basename(src))[0].lower()
    except Exception:  # noqa: BLE001
        return False
try:
    # v3.24.0：从 properties.jsonl 的 RbsSystemType.m_basicSystemType 离线还原系统分类
    from system_classification import extract as syscls_extract, apply_to_glb as syscls_apply
except Exception:  # noqa: BLE001
    syscls_extract = syscls_apply = None
try:
    # v3.25.0：从 properties.jsonl 原生对象记录还原管道几何/水力数值（离线兜底）
    from native_props import extract as native_extract, apply_to_glb as native_apply
except Exception:  # noqa: BLE001
    native_extract = native_apply = None
try:
    # v3.28.4：按修正后的单位口径重算元素表属性 + 机械组系统分类置顶
    from fix_units import patch_glb as fix_units_patch
except Exception:  # noqa: BLE001
    fix_units_patch = None


def apply_revit_api_classification(outdir, src=None, jobdir=None):
    """v3.21.0：补「系统分类」到机械组。

    三级取值，避免 MCP 会话（Revit GUI）不可用时属性丢失：
      1) job 目录缓存（本次转码已导出）
      2) 全局缓存：%TEMP%/rvt2glb-api-cache/<RVT SHA256>.json（跨 job/重启复用）
      3) MCP 在线则现场导出并写入全局缓存
    只有 MCP 在线且能读到当前模型才产出；离线时复用历史结果，不猜测。
    """
    if not (revit_api_available and revit_api_export and revit_api_apply):
        return 0
    try:
        jc = os.path.join(jobdir or os.path.dirname(outdir), "revit_api_props.json")
        gdir = os.path.join(tempfile.gettempdir(), "rvt2glb-api-cache")
        gcache = None
        if src and os.path.isfile(src):
            try:
                gcache = os.path.join(gdir, file_sha256(src)[:32] + ".json")
            except Exception:  # noqa: BLE001
                gcache = None
        props = None
        # 1) job 缓存
        if os.path.isfile(jc):
            with open(jc, encoding="utf-8-sig") as fh:
                props = json.load(fh)
        # 2) 全局缓存
        if not props and gcache and os.path.isfile(gcache):
            with open(gcache, encoding="utf-8-sig") as fh:
                props = json.load(fh)
        # 3) MCP 现场导出（v3.36.0：先校验 Revit 当前打开的文档就是本次的 RVT，防串模）
        live_ok = revit_api_available() and _revit_doc_matches(src)
        if not live_ok and revit_api_available() and src:
            print("[Revit API] 当前 Revit 打开的文档与本次 RVT 不一致，跳过现场导出（仅用缓存）", file=sys.stderr)
        if not props and live_ok:
            props = revit_api_export(jc)
            if props:
                os.makedirs(gdir, exist_ok=True)
                with open(jc, "w", encoding="utf-8") as fh:
                    json.dump(props, fh, ensure_ascii=False)
                if gcache:
                    with open(gcache, "w", encoding="utf-8") as fh:
                        json.dump(props, fh, ensure_ascii=False)
        hits = revit_api_apply(outdir, props) if props else 0
        # v3.24.0/v3.36.0：MCP 在线时再补「属性面板全量可见参数」（v2：含 AsString 回退 + 分组枚举）
        if revit_api_full_export and revit_api_full_apply and live_ok:
            try:
                fc = os.path.join(jobdir or os.path.dirname(outdir), "revit_api_full_v2.json")
                fg = os.path.join(gdir, "full_v2_" + (file_sha256(src)[:32] + ".json" if src and os.path.isfile(src) else "current.json"))
                full = None
                for fp in (fc, fg):
                    if os.path.isfile(fp):
                        with open(fp, encoding="utf-8-sig") as fh:
                            full = json.load(fh)
                        break
                if not full:
                    full = revit_api_full_export(fc)
                    if full:
                        os.makedirs(gdir, exist_ok=True)
                        shutil.copyfile(fc, fg)
                if full:
                    hits += revit_api_full_apply(outdir, full)
            except Exception as exc:  # noqa: BLE001
                print(f"[警告] Revit API 全量参数补数跳过：{exc}", file=sys.stderr)
        return hits
    except Exception:  # noqa: BLE001
        return 0


def apply_fix_units(outdir):
    """v3.28.4：按修正后的单位口径重算元素表属性，并把机械组「系统分类」置顶。"""
    if not fix_units_patch:
        return 0
    try:
        glb = next((os.path.join(outdir, f) for f in sorted(os.listdir(outdir))
                    if f.lower().endswith(".glb")), None)
        return fix_units_patch(glb, os.path.join(outdir, "elements.csv")) if glb else 0
    except Exception as exc:  # noqa: BLE001
        print(f"[警告] 单位口径重算失败：{exc}", file=sys.stderr)
        return 0


def apply_native_props(outdir, jobdir=None):
    """v3.25.0：从 DDC 原生对象记录补回管道尺寸/高程/长度等核心数值。"""
    if not (native_extract and native_apply):
        return 0
    try:
        return native_apply(outdir, native_extract(outdir))
    except Exception as exc:  # noqa: BLE001
        print(f"[警告] 原生属性兜底失败：{exc}", file=sys.stderr)
        return 0


def apply_system_classification(outdir, jobdir=None):
    """v3.24.0：从 RVT 原生枚举离线还原「系统分类」，无需 Revit/MCP 在线。

    优先复用 job 目录缓存（cache 命中 / FBX 修补后秒级重放），
    否则扫描 properties.jsonl 提取 {系统类型名: 系统分类} 并写缓存。
    """
    if not (syscls_extract and syscls_apply):
        return 0
    try:
        jc = os.path.join(jobdir or os.path.dirname(outdir), "system_classification.json")
        if os.path.isfile(jc):
            with open(jc, encoding="utf-8") as fh:
                cached = json.load(fh)
            be, bt = cached.get("by_eid") or {}, cached.get("by_type_name") or {}
        else:
            be, bt = syscls_extract(outdir)
            if be or bt:
                os.makedirs(os.path.dirname(jc) or ".", exist_ok=True)
                with open(jc, "w", encoding="utf-8") as fh:
                    json.dump({"by_eid": be, "by_type_name": bt}, fh, ensure_ascii=False)
        return syscls_apply(outdir, be, bt)
    except Exception as exc:  # noqa: BLE001
        print(f"[警告] 系统分类离线还原失败：{exc}", file=sys.stderr)
        return 0


WORK = os.path.join(tempfile.gettempdir(), "rvt2glb-web")
# v3.6.0：转码缓存——按"文件内容哈希+参数"复用结果，避免重复跑 120 秒引擎解析。
# 缓存放 WORK 之外（clean_work 只清 WORK），重启服务后依然命中。
CACHE = os.path.join(tempfile.gettempdir(), "rvt2glb-cache")
CACHE_MAX = 12                      # 最多缓存的模型数（每个约 100-300 MB）
CACHE_INDEX = "cache_index.json"    # 缓存索引：key -> {files, params, time, ...}
JOBS = {}
LOCK = threading.Lock()
STATUS = {}                 # v3.6.1：每个 job 的阶段状态，供前端轮询显示进度
STATUS_LOCK = threading.Lock()
JOB_SEQ = [0]               # v3.6.1b：job 号自增序号（线程安全），避免同毫秒并发撞号
JOB_SEQ_LOCK = threading.Lock()
CACHE_LOCK = threading.Lock()
CACHE_JOBS = {}                    # v3.7.4：缓存预览专用 job -> 缓存目录（不参与 JOBS 的 LRU 清理）
MAX_BYTES = 1024 * 1024 * 1024  # 1 GB
# 并行转码：同时跑的引擎进程上限（每个引擎单核，按 CPU 核数留 1 核给系统）
MAX_PARALLEL = max(1, min(4, (os.cpu_count() or 2) - 1))
CONVERT_SEM = threading.Semaphore(MAX_PARALLEL)


def human(n):
    if n > 1073741824:
        return f"{n / 1073741824:.2f} GB"
    if n > 1048576:
        return f"{n / 1048576:.1f} MB"
    return f"{max(1, round(n / 1024))} KB"


def status_set(job, phase, **kw):
    """更新任务阶段状态（供前端轮询进度）。"""
    with STATUS_LOCK:
        st = STATUS.setdefault(job, {"start": time.time()})
        st["phase"] = phase
        st["updated"] = time.time()
        st.update(kw)
        # 限制状态表大小
        while len(STATUS) > 64:
            STATUS.pop(next(iter(STATUS)), None)


def status_get(job):
    with STATUS_LOCK:
        return dict(STATUS.get(job, {})) if job in STATUS else None


def new_job_id():
    """生成全局唯一 job 号：毫秒时间戳 + 进程号 + 自增序号，保证同毫秒并发不撞号。"""
    with JOB_SEQ_LOCK:
        JOB_SEQ[0] += 1
        seq = JOB_SEQ[0]
    return f"job_{int(time.time() * 1000)}_{os.getpid() & 0xffff}_{seq:04d}"


def file_sha256(path, chunk=1 << 20):
    """流式计算文件哈希，用于缓存键（不把大文件读进内存）。"""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def cache_key(src, params):
    """缓存键 = 文件 SHA256 + 影响输出的转换参数 + 引擎文件指纹。"""
    fp = file_sha256(src)
    # 引擎升级后旧缓存结果可能不同，用文件大小+mtime 做简单指纹
    try:
        st = os.stat(EXE)
        engine_fp = f"{st.st_size}-{int(st.st_mtime)}"
    except OSError:
        engine_fp = "na"
    canonical = json.dumps(params, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256((fp + "|" + engine_fp + "|" + canonical).encode("utf-8")).hexdigest()[:32]


def cache_load_index():
    try:
        with open(os.path.join(CACHE, CACHE_INDEX), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def cache_save_index(idx):
    os.makedirs(CACHE, exist_ok=True)
    tmp = os.path.join(CACHE, CACHE_INDEX + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(idx, fh, ensure_ascii=False)
    os.replace(tmp, os.path.join(CACHE, CACHE_INDEX))


def cache_get(key):
    """命中返回缓存目录路径，未命中返回 None。"""
    idx = cache_load_index()
    ent = idx.get(key)
    if not ent:
        return None
    d = os.path.join(CACHE, key)
    if not os.path.isdir(d) or not os.path.isfile(os.path.join(d, "result.json")):
        return None
    return d


def cache_put(key, outdir, result):
    """把处理完的 out 目录写入缓存，并做 LRU 淘汰。"""
    with CACHE_LOCK:
        d = os.path.join(CACHE, key)
        tmp = d + ".tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            shutil.copytree(outdir, tmp)
            with open(os.path.join(tmp, "result.json"), "w", encoding="utf-8") as fh:
                json.dump(result, fh, ensure_ascii=False)
            shutil.rmtree(d, ignore_errors=True)
            os.replace(tmp, d)
        except Exception as exc:  # noqa: BLE001
            print(f"[警告] 写入缓存失败：{exc}", file=sys.stderr)
            shutil.rmtree(tmp, ignore_errors=True)
            return
        idx = cache_load_index()
        idx[key] = {"time": time.time(), "result": result}
        # 按时间淘汰最旧的
        while len(idx) > CACHE_MAX:
            old = min(idx, key=lambda k: idx[k].get("time", 0))
            idx.pop(old, None)
            shutil.rmtree(os.path.join(CACHE, old), ignore_errors=True)
        cache_save_index(idx)


def cache_apply(key, outdir):
    """命中缓存：把缓存目录内容复制到新 job 的 out，返回就绪的 result。"""
    src = os.path.join(CACHE, key)
    shutil.copytree(src, outdir)
    with open(os.path.join(src, "result.json"), encoding="utf-8") as fh:
        return json.load(fh)


def free_port(preferred, host="127.0.0.1"):
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    with socket.socket() as s:
        try:
            s.bind((probe_host, preferred))
            return preferred
        except OSError:
            s.bind((probe_host, 0))
            return s.getsockname()[1]


def clean_work():
    if os.path.isdir(WORK):
        for name in os.listdir(WORK):
            shutil.rmtree(os.path.join(WORK, name), ignore_errors=True)
    os.makedirs(WORK, exist_ok=True)


def apply_props(outdir):
    """把 elements.csv 中的属性注入 GLB 节点 extras（含中文参数名与公制值）。"""
    if inject_glb_props is None or read_prop_csv is None:
        return 0
    csv_path = os.path.join(outdir, "elements.csv")
    if not os.path.isfile(csv_path):
        return 0
    try:
        props = read_prop_csv(csv_path)   # 元素表：中文参数名 + 公制值
    except Exception as exc:  # noqa: BLE001
        print(f"[警告] 读取属性表失败：{exc}", file=sys.stderr)
        return 0
    total = 0
    for fn in os.listdir(outdir):
        if fn.lower().endswith(".glb"):
            try:
                total += inject_glb_props(os.path.join(outdir, fn), props,
                                          convert_units=False)
            except Exception as exc:  # noqa: BLE001
                print(f"[警告] 属性注入失败：{exc}", file=sys.stderr)
    return total


def apply_author_meta(outdir):
    """v3.7.6：给交付的 GLB 写入作者署名（glTF asset.extras），幂等。"""
    if stamp_glb_author is None:
        return 0
    n = 0
    for fn in os.listdir(outdir):
        if fn.lower().endswith(".glb"):
            try:
                if stamp_glb_author(os.path.join(outdir, fn)):
                    n += 1
            except Exception as exc:  # noqa: BLE001
                print(f"[警告] 作者署名写入失败 {fn}：{exc}", file=sys.stderr)
    return n


def apply_param_groups(outdir):
    """按 Revit 原生参数分组（m_groupElemId）重组 GLB 的 revit_properties_grouped。

    v3.5.11：从 properties.jsonl 的 ParamDef.m_groupElemId 提取参数名→分组映射，
    这是属性面板一级目录的权威来源，不依赖字段名猜测/配置文件。
    """
    if parse_param_groups_fn is None or split_by_groups_fn is None:
        return 0
    jsonl = os.path.join(outdir, "properties.jsonl")
    if not os.path.isfile(jsonl):
        gz = jsonl + ".gz"
        if os.path.isfile(gz):
            import gzip as _gz
            try:
                with _gz.open(gz, "rt", encoding="utf-8") as src, open(jsonl, "w", encoding="utf-8") as dst:
                    dst.write(src.read())
            except Exception:
                return 0
        else:
            return 0
    try:
        name2group = parse_param_groups_fn(jsonl)
    except Exception as exc:  # noqa: BLE001
        print(f"[警告] 参数分组提取失败：{exc}", file=sys.stderr)
        return 0
    if not name2group:
        return 0
    import struct as _st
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
                length, ctype = _st.unpack("<II", data[off:off + 8])
                chunks.append([ctype, data[off + 8:off + 8 + length]])
                off += 8 + length
            for ch in chunks:
                if ch[0] != 0x4E4F534A:
                    continue
                doc = json.loads(ch[1].decode("utf-8").rstrip(" \x00"))
                for node in doc.get("nodes", []):
                    ex = node.get("extras") or {}
                    zh = ex.get("revit_properties_zh")
                    if not zh:
                        continue
                    by_group = split_by_groups_fn(zh, name2group)
                    old = ex.get("revit_properties_grouped") or {}
                    for g, fields in old.items():
                        if g in ("身份信息", "实例参数", "类型参数", "公式参数"):
                            continue  # 旧 IFC 分组被原生 Revit 分组取代
                        by_group.setdefault(g, {}).update(fields)
                    ex["revit_properties_grouped"] = by_group
                    node["extras"] = ex
                    total += 1
                raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                raw += b" " * ((4 - len(raw) % 4) % 4)
                ch[1] = raw
                break
            version = _st.unpack("<I", data[4:8])[0]
            out = bytearray(_st.pack("<III", 0x46546C67, version,
                                     12 + sum(8 + len(c[1]) for c in chunks)))
            for ctype, payload in chunks:
                out += _st.pack("<II", len(payload), ctype) + payload
            with open(path, "wb") as fh:
                fh.write(out)
        except Exception as exc:  # noqa: BLE001
            print(f"[警告] 参数分组写入失败 {fn}：{exc}", file=sys.stderr)
    return total


def _has_rvt_deep():
    """v3.7.0：RVT 压缩流深度提取能力是否可用（依赖 rvt 包）。"""
    try:
        import rvt  # noqa: F401
        return True
    except ImportError:
        return False


def apply_system_types(outdir, rvt_path=None):
    """v3.21.0：GZIP 流系统类型猜测已停用——通用性验证失败，返回 0 不改 GLB。

    实测 rvt_deep.extract_system_types 在入口大厅/学校小市政模型返回 0 条，
    车库模型只有 1 条错误映射（I→消防强电桥架寂）。"缩写位于类型名前 85~115 字节"
    的布局假设仅对早期地下管网模型成立。真实系统类型由 RvtIO（机械/文字组）
    与 Revit API（系统分类）覆盖，着色仍按 mep_system 前缀取色。
    """
    return 0


def apply_optimization(outdir, preset, only_mep=False):
    """按预设减面；返回统计（失败返回 None，不影响已生成的 GLB）。"""
    if not preset or preset == "preserve" or optimize_glb is None:
        return None
    csv_path = os.path.join(outdir, "elements.csv")
    categories = {}
    if os.path.isfile(csv_path) and read_prop_csv is not None:
        try:
            import csv
            with open(csv_path, encoding="utf-8-sig", newline="") as fh:
                for row in csv.DictReader(fh):
                    categories[row.get("ElementId", "")] = row.get("Category", "")
        except Exception:  # noqa: BLE001
            pass
    stats = []
    for fn in os.listdir(outdir):
        if not fn.lower().endswith(".glb"):
            continue
        glb = os.path.join(outdir, fn)
        try:
            s = optimize_glb(glb, preset, categories, compress_only_mep=only_mep)
            s["file"] = fn
            stats.append(s)
        except Exception as exc:  # noqa: BLE001
            print(f"[警告] 减面失败（保留原模型）：{exc}", file=sys.stderr)
    return stats


def apply_systems(outdir):
    """若转换产出了 IFC，提取 MEP 系统归属并注入 GLB extras.mep_system。"""
    if ifc_parse_systems is None or inject_glb_systems is None:
        return None
    ifc_files = [f for f in os.listdir(outdir) if f.lower().endswith(".ifc")]
    if not ifc_files:
        return None
    ifc_path = os.path.join(outdir, ifc_files[0])
    try:
        parsed = ifc_parse_systems(ifc_path)
        systems, guid_map, guid_meta = parsed[0], parsed[1], parsed[2]
    except Exception as exc:  # noqa: BLE001
        print(f"[警告] IFC 系统提取失败：{exc}", file=sys.stderr)
        return None
    # Revit_Identity 身份字段（v3.5.5）：IFC 有值但 CSV 没有，补进 GLB 属性面板
    identity_map = {}
    if ifc_parse_identity:
        try:
            identity_map = ifc_parse_identity(ifc_path)
        except Exception as exc:  # noqa: BLE001
            print(f"[警告] IFC 身份字段提取失败：{exc}", file=sys.stderr)
    # 直接读原始 elements.csv 拿 GlobalId→ElementId（read_csv 会重命名列，丢掉 GlobalId）
    guid_to_eid = {}
    csv_path = os.path.join(outdir, "elements.csv")
    if os.path.isfile(csv_path):
        try:
            import csv as _csv
            with open(csv_path, encoding="utf-8-sig", newline="") as fh:
                for row in _csv.DictReader(fh):
                    g, eid = row.get("GlobalId"), row.get("ElementId")
                    if g and eid:
                        guid_to_eid[g] = str(eid)
        except Exception:  # noqa: BLE001
            pass
    total = 0
    for fn in os.listdir(outdir):
        if fn.lower().endswith(".glb"):
            try:
                total += inject_glb_systems(os.path.join(outdir, fn), guid_map,
                                            guid_to_eid, guid_meta, identity_map=identity_map)
            except Exception as exc:  # noqa: BLE001
                print(f"[警告] 系统归属注入失败：{exc}", file=sys.stderr)
    # 同步写出系统配置到 outdir（预览器按系统名着色用）
    out_cfg = {"guid_to_system": guid_map,
               "systems": [{"name": s["name"], "count": s["count"]} for s in systems]}
    with open(os.path.join(outdir, "mep_systems.json"), "w", encoding="utf-8") as fh:
        json.dump(out_cfg, fh, ensure_ascii=False)
    return {"systems": len(systems), "hits": total}


class Handler(BaseHTTPRequestHandler):
    server_version = "rvt2glb/1.0"
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        pass

    # ------------------------------------------------------------------ helpers
    def send_bytes(self, body, ctype="application/octet-stream", status=200, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
        try:
            self.wfile.flush()
        except Exception:
            pass

    def send_json(self, obj, status=200):
        self.send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8", status)

    # ------------------------------------------------------------ preview files
    def _serve_preview(self, path):
        if path == "/preview":                      # 相对路径基准需要末尾斜杠
            self.send_bytes(b"", "text/plain", 302, {"Location": "/preview/"})
            return
        rel = path[len("/preview/"):].replace("/", os.sep) or "index.html"
        base = os.path.abspath(PREVIEW)
        full = os.path.abspath(os.path.join(base, rel))
        if full != base and not full.startswith(base + os.sep):
            self.send_json({"ok": False, "error": "无效路径"}, 403)
            return
        if not os.path.isfile(full):
            self.send_json({"ok": False, "error": "文件不存在"}, 404)
            return
        ctype = PREVIEW_MIME.get(os.path.splitext(full)[1].lower(), "application/octet-stream")
        with open(full, "rb") as fh:
            self.send_bytes(fh.read(), ctype)

    # --------------------------------------------------------------------- GET
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/preview" or u.path.startswith("/preview/"):
            self._serve_preview(u.path)
            return
        # /web/* 别名：让 IIS 与本地服务的相对路径一致（预览页"返回工作台"用 ../web/index.html）
        if u.path.startswith("/web/"):
            rel = u.path[len("/web/"):].replace("/", os.sep) or "index.html"
            base = os.path.abspath(WEB)
            full = os.path.abspath(os.path.join(base, rel))
            if full != base and not full.startswith(base + os.sep):
                self.send_json({"ok": False, "error": "无效路径"}, 403)
                return
            if not os.path.isfile(full):
                self.send_json({"ok": False, "error": "文件不存在"}, 404)
                return
            ctype = PREVIEW_MIME.get(os.path.splitext(full)[1].lower(), "application/octet-stream")
            with open(full, "rb") as fh:
                self.send_bytes(fh.read(), ctype)
            return
        if u.path in ("/", "/index.html"):
            path = os.path.join(WEB, "index.html")
            with open(path, "rb") as fh:
                self.send_bytes(fh.read(), "text/html; charset=utf-8")
            return
        if u.path in ("/convert", "/convert.html"):
            path = os.path.join(WEB, "convert.html")
            with open(path, "rb") as fh:
                self.send_bytes(fh.read(), "text/html; charset=utf-8")
            return
        if u.path == "/health":
            idx = cache_load_index()
            self.send_json({"ok": True, "exe": os.path.isfile(EXE), "repair": repair_glb is not None,
                            "preview": os.path.isfile(os.path.join(PREVIEW, "index.html")),
                            "optimize": optimize_glb is not None,
                            "presets": sorted(OPT_PRESETS),
                            "cache": len(idx), "cache_max": CACHE_MAX,
                            "parallel": MAX_PARALLEL,
                            "deepflow": _has_rvt_deep()})
            return
        if u.path == "/cache/list":
            # v3.7.4：缓存清单，供转码页随时预览历史模型（不重新转码）
            idx = cache_load_index()
            items = []
            for key, ent in sorted(idx.items(), key=lambda kv: kv[1].get("time", 0), reverse=True):
                d = os.path.join(CACHE, key)
                if not os.path.isdir(d):
                    continue
                r = ent.get("result") or {}
                files = r.get("files") or []
                glb = next((f for f in files if str(f.get("name", "")).lower().endswith(".glb")), None)
                if not glb:
                    continue
                size = os.path.getsize(os.path.join(d, glb["name"])) if os.path.isfile(os.path.join(d, glb["name"])) else 0
                items.append({
                    "key": key, "name": glb["name"], "size": size, "sizeText": human(size),
                    "time": ent.get("time", 0),
                    "elements": (r.get("stats") or {}).get("elements"),
                    "system_types": r.get("system_types"),
                })
            self.send_json({"ok": True, "items": items, "max": CACHE_MAX})
            return
        if u.path == "/cache/preview":
            # 把缓存目录注册成只读预览 job，返回预览参数；不复制文件。
            key = (parse_qs(u.query).get("key") or [""])[0]
            d = os.path.join(CACHE, key)
            if not key or not os.path.isdir(d):
                self.send_json({"ok": False, "error": "缓存项不存在"}, 404)
                return
            ridx = cache_load_index()
            ent = ridx.get(key) or {}
            r = ent.get("result") or {}
            glb = next((f.get("name") for f in (r.get("files") or [])
                        if str(f.get("name", "")).lower().endswith(".glb")), None)
            if not glb or not os.path.isfile(os.path.join(d, glb)):
                self.send_json({"ok": False, "error": "缓存项缺少 GLB"}, 404)
                return
            cjob = "cache_" + key[:12]
            with LOCK:
                CACHE_JOBS[cjob] = d
            self.send_json({"ok": True, "job": cjob, "file": glb})
            return
        if u.path == "/cache/delete":
            # 删除单个缓存项（清磁盘 + 索引），用于释放空间
            key = (parse_qs(u.query).get("key") or [""])[0]
            if not key or not os.path.isdir(os.path.join(CACHE, key)):
                self.send_json({"ok": False, "error": "缓存项不存在"}, 404)
                return
            shutil.rmtree(os.path.join(CACHE, key), ignore_errors=True)
            idx = cache_load_index(); idx.pop(key, None); cache_save_index(idx)
            for cj in [k for k, v in CACHE_JOBS.items() if os.path.basename(v) == key]:
                CACHE_JOBS.pop(cj, None)
            self.send_json({"ok": True})
            return
        if u.path == "/status":
            job = (parse_qs(u.query).get("job") or [""])[0]
            st = status_get(job)
            if not st:
                self.send_json({"ok": False, "error": "未知任务"}, 404)
                return
            self.send_json({"ok": True, "job": job, **st})
            return
        if u.path == "/download":
            q = parse_qs(u.query)
            job = (q.get("job") or [""])[0]
            name = (q.get("file") or [""])[0]
            out = JOBS.get(job) or CACHE_JOBS.get(job)
            if not out or not name or os.path.basename(name) != name:
                self.send_json({"ok": False, "error": "无效的下载请求"}, 400)
                return
            path = os.path.join(out, name)
            if not os.path.isfile(path):
                self.send_json({"ok": False, "error": "文件不存在"}, 404)
                return
            size = os.path.getsize(path)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Accept-Ranges", "none")
            self.end_headers()
            with open(path, "rb") as fh:
                while True:
                    chunk = fh.read(1 << 20)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            try:
                self.wfile.flush()
            except Exception:
                pass
            return
        if u.path == "/chunk":
            # small ranged read: the page assembles the file from these, so a
            # dropped connection costs one 1 MB retry instead of the whole file
            q = parse_qs(u.query)
            job = (q.get("job") or [""])[0]
            name = (q.get("file") or [""])[0]
            out = JOBS.get(job) or CACHE_JOBS.get(job)
            if not out or not name or os.path.basename(name) != name:
                self.send_json({"ok": False, "error": "无效的下载请求"}, 400)
                return
            path = os.path.join(out, name)
            if not os.path.isfile(path):
                self.send_json({"ok": False, "error": "文件不存在"}, 404)
                return
            size = os.path.getsize(path)
            try:
                off = max(0, int((q.get("offset") or ["0"])[0]))
                ln = max(1, min(int((q.get("len") or ["1048576"])[0]), 8 << 20))
            except ValueError:
                self.send_json({"ok": False, "error": "参数无效"}, 400)
                return
            ln = min(ln, size - off)
            if off >= size or ln <= 0:
                self.send_json({"ok": False, "error": "偏移超出文件"}, 416)
                return
            with open(path, "rb") as fh:
                fh.seek(off)
                data = fh.read(ln)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Total-Size", str(size))
            self.send_header("X-Offset", str(off))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            try:
                self.wfile.flush()
            except Exception:
                pass
            return
        self.send_json({"ok": False, "error": "not found"}, 404)

    # -------------------------------------------------------------------- POST
    def do_POST(self):
        try:
            self._post()
        except Exception as exc:  # noqa: BLE001
            import traceback
            with open(os.path.join(ROOT, "error.log"), "a", encoding="utf-8") as fh:
                fh.write(traceback.format_exc() + "\n")
            try:
                self.send_json({"ok": False, "error": f"服务端异常：{exc}"}, 500)
            except Exception:  # noqa: BLE001
                pass

    def _post(self):
        u = urlparse(self.path)
        if u.path == "/repair":
            self._repair(u)
            return
        if u.path != "/convert":
            self.send_json({"ok": False, "error": "not found"}, 404)
            return
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        t_upload = time.time()   # v3.20.0：端到端计时起点（含上传）
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            self.send_json({"ok": False, "error": "没有收到文件内容"}, 400)
            return
        if length > MAX_BYTES:
            self.send_json({"ok": False, "error": "文件超过 1 GB 上限"}, 413)
            return

        name = os.path.basename(q.get("name") or "model.rvt")
        job = new_job_id()   # v3.6.1b：自增序号保证并行请求 job 号唯一
        jobdir = os.path.join(WORK, job)
        outdir = os.path.join(jobdir, "out")   # must not exist yet: the engine refuses existing dirs
        os.makedirs(jobdir, exist_ok=True)
        src = os.path.join(jobdir, name)
        status_set(job, "uploading", name=name, size=length, phase_label="接收文件")

        remaining = length
        try:
            with open(src, "wb") as fh:
                while remaining > 0:
                    chunk = self.rfile.read(min(1 << 20, remaining))
                    if not chunk:
                        break
                    fh.write(chunk)
                    remaining -= len(chunk)
        except Exception as exc:  # noqa: BLE001
            self.send_json({"ok": False, "error": f"接收文件失败：{exc}"}, 500)
            return

        # v3.6.0：缓存键 = 文件哈希 + 参数 + 引擎指纹。命中直接复用，跳过引擎解析。
        # v3.7.0：去掉人工系统表指纹——系统类型从 RVT 流提取，已由 src 哈希覆盖。
        cache_params = {
            "appearance": q.get("appearance", ""), "tess": q.get("tess", ""),
            "gltf": q.get("gltf", "0"), "optimize": q.get("optimize", "preserve"),
            "meponly": q.get("meponly", "0"),
            "fbxhash": q.get("fbxhash", ""),   # v3.6.3：FBX 纳入缓存键，避免重复修补
            "deepflow": "v2",                  # v3.7.1：全量类型识别后升版，避免命中旧规则缓存
            "props": "v3.37",                  # v3.37.0：布尔是/否+英尺族参数换算+系统归属 API 权威覆盖
        }
        try:
            key = cache_key(src, cache_params)
        except Exception:
            key = None
        with STATUS_LOCK:
            STATUS.setdefault(job, {})["cache_key"] = key   # 供 /repair 成功后回写缓存
        use_cache = q.get("cache", "1") != "0"
        hit = cache_get(key) if (key and use_cache) else None
        if hit:
            # 命中：outdir 尚未创建，cache_apply 会 copytree 过去
            try:
                result = cache_apply(key, outdir)
            except Exception as exc:  # noqa: BLE001
                result = None
                print(f"[警告] 缓存读取失败，回退重转：{exc}", file=sys.stderr)
            if result:
                # v3.18.0：缓存命中也重新应用 RvtIO 属性（缓存目录已存 rvtio_props.json），
                # 保证属性规则升级后旧缓存不会缺文字/机械组字段；不重读 RVT，仍秒级。
                if rvtio_apply:
                    try:
                        _cached_props = os.path.join(hit, "rvtio_props.json")
                        if os.path.isfile(_cached_props):
                            with open(_cached_props, encoding="utf-8") as fh:
                                rvtio_apply(outdir, json.load(fh))
                    except Exception as exc:  # noqa: BLE001
                        print(f"[警告] 缓存命中后属性恢复失败：{exc}", file=sys.stderr)
                # v3.19.0：缓存命中也恢复系统分类（缓存目录已存 revit_api_props.json）
                try:
                    _api_cache = os.path.join(hit, "revit_api_props.json")
                    if os.path.isfile(_api_cache):
                        with open(_api_cache, encoding="utf-8-sig") as fh:
                            revit_api_apply(outdir, json.load(fh))
                except Exception:  # noqa: BLE001
                    pass
                # v3.25.0：缓存命中重放原生对象记录兜底 + 离线系统分类
                try:
                    apply_native_props(outdir, os.path.dirname(outdir))
                    apply_system_classification(outdir, os.path.dirname(outdir))
                except Exception:  # noqa: BLE001
                    pass
                # v3.29.0：缓存命中重算元素表公制单位（修复旧缓存面积/长度错值）
                apply_fix_units(outdir)
                # v3.22.0/v3.37.1：字段名中文化放在 fix_units 之后（原始英尺英文参数先换算再改名）
                if zh_translate_glb:
                    try:
                        zh_translate_glb(outdir)
                    except Exception:  # noqa: BLE001
                        pass
                # v3.36.0：缓存命中重放 Revit API 全量属性（放在 fix_units 之后，避免被 CSV 回写覆盖）
                try:
                    if revit_api_apply:
                        apply_revit_api_classification(outdir, src, os.path.dirname(outdir))
                except Exception:  # noqa: BLE001
                    pass
                # v3.37.0：缓存命中重放 Revit API 全量属性 v2（缓存目录已存 revit_api_full_v2.json，
                # 不依赖 Revit 是否仍打开该模型）
                try:
                    _full_cache = os.path.join(hit, "revit_api_full_v2.json")
                    if revit_api_full_apply and os.path.isfile(_full_cache):
                        with open(_full_cache, encoding="utf-8-sig") as fh:
                            revit_api_full_apply(outdir, json.load(fh))
                except Exception as exc:  # noqa: BLE001
                    print(f"[警告] 缓存命中 Revit 全量属性重放跳过：{exc}", file=sys.stderr)
                with LOCK:
                    JOBS[job] = outdir
                    while len(JOBS) > 12:
                        old, path = next(iter(JOBS.items()))
                        JOBS.pop(old, None)
                        shutil.rmtree(os.path.dirname(path), ignore_errors=True)
                status_set(job, "done", name=name, elapsed=0.0, cached=True, phase_label="缓存命中")
                result = dict(result)
                result.update({"ok": True, "job": job, "elapsed": 0.0,
                               "cached": True, "cache_key": key})
                self.send_json(result)
                return
        # 未命中：调用引擎（信号量限制并行度，避免多进程吃满内存）
        shutil.rmtree(outdir, ignore_errors=True)
        args = [EXE, src, "-o", outdir, "--out-name", "auto", "--csv"]
        if q.get("appearance") == "neutral":
            args.append("--neutral")
        if q.get("tess") == "coarse":
            args += ["--tessellation", "coarse"]
        # 属性必须完整：始终导出 IFC（系统三字段来源，v2.4.2 起忽略前端 ifc=0）
        # 前端转码页曾显式传 ifc=0（未勾选），导致系统字段/着色缺失——强制开启兜底。
        args.append("--ifc")
        # 默认导出 properties.jsonl（v3.5.11：Revit 参数分组 m_groupElemId 来源）
        args.append("--properties")
        if q.get("props") == "1":
            pass  # 已默认包含
        if q.get("gltf") == "1":
            args.append("--gltf")

        t0 = time.time()
        # v3.20.0 提速：RvtIO 独立解析 RVT 需 ~36s，与引擎解析（~14s）并行，
        # 用后台线程提前启动，引擎完成后直接 join，省去串行等待。
        _rvtio_cache = os.path.join(jobdir, 'rvtio_props.json')
        _rvtio_future = {"props": None, "done": threading.Event()}

        def _rvtio_worker():
            if rvtio_extract:
                try:
                    _rvtio_future["props"] = rvtio_extract(src, _rvtio_cache)
                except Exception:  # noqa: BLE001
                    pass
            _rvtio_future["done"].set()

        threading.Thread(target=_rvtio_worker, daemon=True).start()
        status_set(job, "queued", name=name, phase_label="排队等待（并行上限已满）")
        with CONVERT_SEM:
            status_set(job, "converting", name=name, phase_label="引擎解析 · 几何三角化")
            try:
                proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                                      errors="replace", timeout=3600, creationflags=0x08000000)
                code, out, err = proc.returncode, proc.stdout, proc.stderr
            except subprocess.TimeoutExpired:
                status_set(job, "failed", name=name, phase_label="转换超时")
                self.send_json({"ok": False, "error": "转换超时（超过 60 分钟）"}, 500)
                return
            except Exception as exc:  # noqa: BLE001
                status_set(job, "failed", name=name, phase_label="引擎启动失败")
                self.send_json({"ok": False, "error": f"无法启动转换引擎：{exc}"}, 500)
                return
        engine_secs = round(time.time() - t0, 1)  # v3.20.0：引擎阶段单独记

        if code not in (0, 2) or not os.path.isdir(outdir):
            # v3.23.0：DDC 引擎（rvt-rs 2.0.2）分页校验失败时自动回退到 rvt-rs v0.30.0
            _ddc_log = (out or "") + (err or "")
            _fb_ok = False
            if rvt_fb_available and ("scalar count/depth budget" in _ddc_log or code == 1):
                status_set(job, "converting", name=name, phase_label="rvt-rs v0.30.0 兜底解析")
                try:
                    _fb = rvt_fb_convert(src, outdir, name)
                    if _fb and _fb.get("ok"):
                        _fb_ok = True
                        out = _fb.get("log") or ""
                        err = ""
                        code = 0
                        print(f"[兜底引擎] rvt-rs v0.30.0 成功：{_fb.get('element_id_nodes')} 构件", file=sys.stderr)
                except Exception as exc:  # noqa: BLE001
                    print(f"[兜底引擎] 失败：{exc}", file=sys.stderr)
            if not _fb_ok:
                status_set(job, "failed", name=name, phase_label="转换失败")
                self.send_json({"ok": False, "error": f"转换失败（退出码 {code}）",
                                "log": _ddc_log}, 500)
                return
        status_set(job, "post", name=name, phase_label="注入属性 / 系统 / 分组 / 减面")

        files = []
        for fn in sorted(os.listdir(outdir)):
            p = os.path.join(outdir, fn)
            if os.path.isfile(p):
                files.append({"name": fn, "size": os.path.getsize(p),
                              "sizeText": human(os.path.getsize(p))})
        files.sort(key=lambda f: (not f["name"].lower().endswith(".glb"), f["name"]))

        stats = {}
        refused = 0
        summary = os.path.join(outdir, "summary.json")
        if os.path.isfile(summary):
            try:
                with open(summary, encoding="utf-8") as fh:
                    s = json.load(fh)
                t = s.get("totals", {})
                stats = {"elements": t.get("active_elements"),
                         "mesh": t.get("mesh_elements"),
                         "triangles": t.get("triangles")}
                gc = t.get("geometry_counts", {}) or {}
                refused = int(gc.get("planar_component_refused", 0) or 0)
            except Exception:  # noqa: BLE001
                pass

        _pt = time.time()  # v3.20.0：后处理阶段计时
        props_hits = apply_props(outdir)
        print(f"[计时] apply_props {round(time.time()-_pt,1)}s", file=sys.stderr)
        _pt = time.time()
        sys_stats = apply_systems(outdir)
        print(f"[计时] apply_systems {round(time.time()-_pt,1)}s", file=sys.stderr)
        _pt = time.time()
        group_hits = apply_param_groups(outdir)   # v3.5.11：Revit 原生参数分组
        print(f"[计时] apply_param_groups {round(time.time()-_pt,1)}s", file=sys.stderr)
        # v3.15.0：RvtIO 独立读取器补回引擎 REFUSED 的属性（只补缺失字段）
        # v3.20.0：已在引擎阶段并行启动，这里只等结果（几乎零耗时）
        if rvtio_extract and rvtio_apply:
            try:
                _pt = time.time()
                _rvtio_future["done"].wait(timeout=900)
                _rvtio_props = _rvtio_future["props"]
                print(f"[计时] rvtio_extract(并行等待) {round(time.time()-_pt,1)}s", file=sys.stderr)
                if _rvtio_props:
                    _pt = time.time()
                    rvtio_apply(outdir, _rvtio_props)
                    print(f"[计时] rvtio_apply {round(time.time()-_pt,1)}s", file=sys.stderr)
            except Exception as exc:  # noqa: BLE001
                print(f"[警告] RvtIO 属性补充失败：{exc}", file=sys.stderr)
        _pt = time.time()
        type_hits = apply_system_types(outdir, src)  # v3.7.0：从 RVT 流提取系统类型直接关联
        print(f"[计时] apply_system_types {round(time.time()-_pt,1)}s", file=sys.stderr)
        # v3.25.0：从原生对象记录补回管道几何/水力数值（RvtIO/DDC 双失败时的兜底）
        _pt = time.time()
        _native_hits = apply_native_props(outdir, os.path.dirname(outdir))
        print(f"[计时] native_props {round(time.time()-_pt,1)}s", file=sys.stderr)
        # v3.24.0：从 RVT 原生 RbsSystemType.m_basicSystemType 离线还原「系统分类」
        _pt = time.time()
        _cls_hits = apply_system_classification(outdir, os.path.dirname(outdir))
        print(f"[计时] system_classification {round(time.time()-_pt,1)}s", file=sys.stderr)
        if _cls_hits:
            print(f"[系统分类] RVT 枚举注入 {_cls_hits} 个节点", file=sys.stderr)
        # v3.29.0：按修正后的单位口径重算元素表属性 + 机械组系统分类置顶
        apply_fix_units(outdir)
        # v3.20.0/v3.37.1：英文字段名批量中文化（放在 fix_units 之后：原始英尺英文参数先换算再改名）
        if zh_translate_glb:
            zh_translate_glb(outdir)
        # v3.19.0/v3.36.0：Revit 原生 API 补全量属性放最后——fix_units 会按 elements.csv
        # 重写数值（会把 API 纠正过的管件公称直径/角度、中文类别覆盖回旧值），必须在其后
        _pt = time.time()
        _api_hits = apply_revit_api_classification(outdir, src, os.path.dirname(outdir))
        print(f"[计时] revit_api {round(time.time()-_pt,1)}s", file=sys.stderr)
        if _api_hits:
            print(f"[Revit API] 属性注入 {_api_hits} 个节点", file=sys.stderr)
        apply_author_meta(outdir)                    # v3.7.6：写入作者署名到 GLB asset
        preset = q.get("optimize", "preserve")
        if preset not in OPT_PRESETS:
            preset = "preserve"
        _pt = time.time()
        opt_stats = apply_optimization(outdir, preset, q.get("meponly") == "1")
        print(f"[计时] apply_optimization {round(time.time()-_pt,1)}s", file=sys.stderr)
        # 文件大小已变，重新生成列表
        if opt_stats:
            files = []
            for fn in sorted(os.listdir(outdir)):
                p = os.path.join(outdir, fn)
                if os.path.isfile(p):
                    files.append({"name": fn, "size": os.path.getsize(p),
                                  "sizeText": human(os.path.getsize(p))})
            files.sort(key=lambda f: (not f["name"].lower().endswith(".glb"), f["name"]))

        with LOCK:
            JOBS[job] = outdir
            while len(JOBS) > 12:
                old, path = next(iter(JOBS.items()))
                JOBS.pop(old, None)
                shutil.rmtree(os.path.dirname(path), ignore_errors=True)

        # v3.20.0：elapsed 改为端到端（上传→引擎→后处理→缓存），真实反映用户等待时间
        elapsed = round(time.time() - t_upload, 1)
        post_secs = round(elapsed - (t_upload and (t0 - t_upload) or 0) - engine_secs, 1)
        result = {"ok": True, "job": job, "elapsed": elapsed, "files": files,
                  "stats": stats, "refused": refused, "repair": repair_glb is not None,
                  "props": props_hits, "optimize": opt_stats,
                  "systems": sys_stats, "system_types": type_hits,
                  "engine_secs": engine_secs, "post_secs": post_secs,
                  "log": ((out or "") + "\n" + (err or "")).strip()}
        # v3.6.0：写入缓存（result 里去掉 job/elapsed，命中时会重新生成）
        if key and use_cache:
            cache_result = {k: v for k, v in result.items() if k not in ("job", "elapsed")}
            cache_put(key, outdir, cache_result)
            # v3.18.0：把 RvtIO 属性 JSON 一并写入缓存，命中后可直接重放到 GLB
            _props_src = os.path.join(os.path.dirname(outdir), "rvtio_props.json")
            if rvtio_apply and os.path.isfile(_props_src):
                try:
                    shutil.copyfile(_props_src, os.path.join(CACHE, key, "rvtio_props.json"))
                except Exception as exc:  # noqa: BLE001
                    print(f"[警告] 缓存属性写入失败：{exc}", file=sys.stderr)
            # v3.19.0：Revit API 系统分类 JSON 一并写入缓存
            _api_src = os.path.join(os.path.dirname(outdir), "revit_api_props.json")
            if os.path.isfile(_api_src):
                try:
                    shutil.copyfile(_api_src, os.path.join(CACHE, key, "revit_api_props.json"))
                except Exception as exc:  # noqa: BLE001
                    print(f"[警告] 缓存属性写入失败：{exc}", file=sys.stderr)
            # v3.24.0：离线系统分类映射一并写入缓存
            _cls_src = os.path.join(os.path.dirname(outdir), "system_classification.json")
            if os.path.isfile(_cls_src):
                try:
                    shutil.copyfile(_cls_src, os.path.join(CACHE, key, "system_classification.json"))
                except Exception as exc:  # noqa: BLE001
                    print(f"[警告] 缓存属性写入失败：{exc}", file=sys.stderr)
            # v3.37.0：Revit API 全量属性 v2 一并写入缓存（命中时可离线重放）
            _full_src = os.path.join(os.path.dirname(outdir), "revit_api_full_v2.json")
            if os.path.isfile(_full_src):
                try:
                    shutil.copyfile(_full_src, os.path.join(CACHE, key, "revit_api_full_v2.json"))
                except Exception as exc:  # noqa: BLE001
                    print(f"[警告] 缓存全量属性写入失败：{exc}", file=sys.stderr)
        status_set(job, "done", name=name, elapsed=elapsed, engine_secs=engine_secs,
                   post_secs=post_secs, phase_label="完成")
        self.send_json(result)

    def _repair(self, u):
        """POST /repair?job=... with an FBX body: swap dropped faces back in."""
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        job = q.get("job") or ""
        outdir = JOBS.get(job)
        if not outdir:
            self.send_json({"ok": False, "error": "无效的任务"}, 400)
            return
        if repair_glb is None:
            self.send_json({"ok": False, "error": "修补模块不可用"}, 501)
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            self.send_json({"ok": False, "error": "没有收到 FBX 内容"}, 400)
            return

        fbx_path = os.path.join(os.path.dirname(outdir), "repair.fbx")
        left = length
        with open(fbx_path, "wb") as fh:
            while left > 0:
                chunk = self.rfile.read(min(1 << 20, left))
                if not chunk:
                    break
                fh.write(chunk)
                left -= len(chunk)

        glb = next((f for f in sorted(os.listdir(outdir)) if f.lower().endswith(".glb")), None)
        if not glb:
            status_set(job, "failed", phase_label="修补失败：无 GLB")
            self.send_json({"ok": False, "error": "输出目录里没有 GLB"}, 400)
            return
        status_set(job, "repair", phase_label="FBX 修补被丢弃的面")
        try:
            repairs = repair_glb(os.path.join(outdir, glb), fbx_path)
        except Exception as exc:  # noqa: BLE001
            status_set(job, "failed", phase_label="修补失败")
            self.send_json({"ok": False, "error": f"修补失败：{exc}"}, 500)
            return

        props_hits = apply_props(outdir)   # 修补会重写 GLB，重新注入属性
        apply_systems(outdir)              # 同步恢复 MEP 系统归属
        apply_param_groups(outdir)         # 同步恢复 Revit 原生参数分组
        _repair_src = next((os.path.join(os.path.dirname(outdir), f)
                            for f in os.listdir(os.path.dirname(outdir))
                            if f.lower().endswith((".rvt", ".rfa"))), None)
        apply_system_types(outdir, _repair_src)  # 同步恢复 RVT 流提取的系统类型注入
        # v3.15.0：复用已导出的 RvtIO 属性，修补重写后补回缺失字段
        if rvtio_apply and _repair_src:
            try:
                _rvtio_cache = os.path.join(os.path.dirname(outdir), 'rvtio_props.json')
                if os.path.isfile(_rvtio_cache):
                    with open(_rvtio_cache, encoding="utf-8") as fh:
                        rvtio_apply(outdir, json.load(fh))
            except Exception as exc:  # noqa: BLE001
                print(f"[警告] RvtIO 修补后属性恢复失败：{exc}", file=sys.stderr)
        # v3.25.0：修补重写后恢复原生兜底 / 离线系统分类 / 字段中文化
        apply_native_props(outdir, os.path.dirname(outdir))
        apply_system_classification(outdir, os.path.dirname(outdir))
        apply_fix_units(outdir)                   # v3.29.0：修补后重算单位并置顶系统分类
        if zh_translate_glb:                      # v3.37.1：先换算后中文化
            try:
                zh_translate_glb(outdir)
            except Exception:  # noqa: BLE001
                pass
        # v3.36.0：Revit API 全量属性放 fix_units 之后（避免被 CSV 回写覆盖）
        apply_revit_api_classification(outdir, _repair_src, os.path.dirname(outdir))
        apply_author_meta(outdir)                # v3.7.6：修补重写后恢复作者署名
        files = []
        for fn in sorted(os.listdir(outdir)):
            p = os.path.join(outdir, fn)
            if os.path.isfile(p):
                files.append({"name": fn, "size": os.path.getsize(p),
                              "sizeText": human(os.path.getsize(p))})
        files.sort(key=lambda f: (not f["name"].lower().endswith(".glb"), f["name"]))
        status_set(job, "done", phase_label="完成（已修补）")
        # v3.6.3：把修补后的 GLB 回写缓存，并标记"已含该 FBX 修补"，
        # 下次同模型+同 FBX 命中缓存即可跳过修补，不再等待。
        cache_key_val = status_get(job).get("cache_key") if status_get(job) else None
        if cache_key_val:
            idx = cache_load_index()
            old_result = (idx.get(cache_key_val) or {}).get("result") or {}
            cache_result = {k: v for k, v in old_result.items() if k not in ("job", "elapsed")}
            cache_result.update({"files": files, "fbx_repaired": True, "props": props_hits})
            cache_put(cache_key_val, outdir, cache_result)
        self.send_json({"ok": True, "job": job, "files": files, "repairs": repairs,
                        "props": props_hits, "fbx_repaired": True})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--open", action="store_true")
    ap.add_argument("--host", default="127.0.0.1",
                    help="绑定地址：默认仅本机(127.0.0.1)；服务器部署传 0.0.0.0 允许局域网访问")
    a = ap.parse_args()

    if not os.path.isfile(EXE):
        print(f"[错误] 找不到转换引擎：{EXE}")
        sys.exit(1)
    clean_work()
    port = free_port(a.port, a.host)
    # 局域网部署时 URL 用本机可访问地址显示；绑定地址按 --host
    show_host = "127.0.0.1" if a.host in ("0.0.0.0", "") else a.host
    url = f"http://{show_host}:{port}/"
    srv = ThreadingHTTPServer((a.host, port), Handler)
    print("=" * 56)
    print("  RVT → GLB 离线转换器已启动")
    print(f"  地址：{url}")
    if a.host == "0.0.0.0":
        print("  监听所有网卡，局域网可访问（服务器部署模式）")
    print("  关闭本窗口即停止服务")
    print("=" * 56)
    if a.open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()







