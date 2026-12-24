"""RVT 深度读取（v3.21.0 起仅作诊断工具，不参与转码）。

【质量检查结论 2026-12-22】此路径通用性验证失败，已从转码链路停用：
  · 入口大厅 / 学校小市政模型：0 条映射
  · 车库模型：1 条错误映射（I→消防强电桥架寂）
  · 仅早期地下管网模型有效（缩写位于类型名前 85~115 字节的布局假设）
  真实系统类型改由 RvtIO（机械/文字组）与 Revit API（系统分类）覆盖。
  本文件保留供独立诊断/研究 RVT 压缩流，server.py 不再调用。


原理（rvt-rs / Apache-2.0, DrunkOnJava/rvt-rs 的 stream_layout + compression 实测）：
  Revit 的 Formats/Latest、Global/*、Partitions/N 流是分页 gzip：
  每 64896 字节 gzip 数据后插入 353 字节校验页尾，剥掉页尾后是标准 gzip；
  一个流可含多个 gzip member，逐个 raw-DEFLATE 解压即得原始数据。
  本项目不支持 Revit API，但系统族类型名（如\"设计污水管道\"）就藏在这些流里，
  IFC / elements.csv 都拿不到——这是引擎读不到系统类型的真正原因。

依赖：需 pip install rvt（纯净室读取器，仅用于读 OLE 流；未安装时优雅降级）。
用法：
  from rvt_deep import extract_system_types
  mapping = extract_system_types(rvt_path)      # {缩写: 系统类型名}

v3.21.0：已删除废弃的 auto_fill_system_types_csv（配套 web/system_types.csv 系统表
路线，v3.7.0 起转码链路改为直接 extract_system_types，不再依赖人工 CSV）。
"""

# 作者：刘志海 · lzh11233@163.com
import os
import re
import sys

DATA_LEN = 64896
GAP_LEN = 353
UNIT_LEN = DATA_LEN + GAP_LEN
GZIP_MAGIC = b"\x1f\x8b\x08"
MAX_MEMBER = 512 * 1024 * 1024

# 系统类型名：全量语义白名单（不限"设计"前缀）。
# 实测类型名形态多样：设计污水管道 / 一次采暖热水供水 / 废水 / 循环回水 /
# 高区采暖热水回水 / 干式消防系统 / 消防水炮系统 / 虹吸雨水 / 膨胀水管 …
# 只认"设计XX管道"会漏掉 RG/RH/F/XJ/XH 等大批系统，必须全量识别。
_TYPE_RE = re.compile(r"[\u4e00-\u9fa5]{2,16}")
_TYPE_ROOTS = (
    "管道", "供水", "回水", "热水", "冷水", "污水", "雨水", "废水", "中水",
    "消防", "喷淋", "消火栓", "给水", "排水", "燃气", "通信", "电视",
    "循环", "采暖", "水幕", "雨淋", "水炮", "通气", "膨胀", "虹吸",
    "压力", "干式", "湿式", "预作用", "其他", "自来水", "通风", "事故",
)
_TYPE_EXCLUDE = ("腝瀸", "暖通", "给排水", "管道井", "卫生间", "管道占位符")


def _is_system_type(s):
    """全量判断中文串是否系统类型名（语义白名单 + 排除噪声）。"""
    if not _TYPE_RE.fullmatch(s or ""):
        return False
    if any(x in s for x in _TYPE_EXCLUDE):
        return False
    return any(root in s for root in _TYPE_ROOTS)


def _has_rvt():
    try:
        import rvt  # noqa: F401
        return True
    except ImportError:
        return False


def strip_gaps(stored):
    """剥掉每隔 64896 字节插入的 353 字节校验页尾。"""
    if len(stored) <= DATA_LEN:
        return stored
    out = bytearray()
    for i in range(0, len(stored), UNIT_LEN):
        out.extend(stored[i:i + DATA_LEN])
    return bytes(out)


def inflate_members(clean):
    """逐 member raw-DEFLATE 解压，返回 [(offset, data)]。"""
    import zlib
    res = []
    i = 0
    while True:
        j = clean.find(GZIP_MAGIC, i)
        if j < 0:
            break
        body = clean[j + 10:]
        if not body:
            break
        d = zlib.decompressobj(-15)
        try:
            out = d.decompress(body, MAX_MEMBER)
            if d.eof:
                res.append((j, out))
                i = j + 10 + (len(body) - len(d.unused_data))
                continue
        except Exception:
            pass
        i = j + 3
    return res


def _utf16_strings(data, minlen=2):
    """提取 UTF-16LE 可读串，兼容奇偶对齐。"""
    out = []
    for base in (0, 1):
        i, buf, st = base, [], base
        while i + 1 < len(data):
            code = data[i] | (data[i + 1] << 8)
            ok = (0x4e00 <= code <= 0x9fa5) or (0x20 <= code <= 0x7e)
            if ok:
                if not buf:
                    st = i
                buf.append(chr(code))
                i += 2
            else:
                if len(buf) >= minlen:
                    out.append((st, "".join(buf)))
                buf = []
                i += 2
        if len(buf) >= minlen:
            out.append((st, "".join(buf)))
    return out


def _is_abbr(s):
    """缩写：W / Y / Xs / ZP / Jz 等，排除 al/m/ati 噪声。"""
    return bool(re.fullmatch(r"[A-Z][A-Za-z]{0,2}", s))


def extract_system_types(rvt_path, stream_names=None, verbose=False):
    """从 RVT 解压流提取 {缩写: 系统类型名}。

    证据：Partitions/21 的系统族类型定义里，类型名前后 ~500 字节内
    带类型缩写（W→设计污水管道、Y→设计雨水管道、Xs→设计室外消火栓管道、
    ZP→设计喷淋管道、ZJ→设计燃气管道…）。
    """
    if not _has_rvt():
        if verbose:
            print("[rvt_deep] rvt 包未安装，跳过深度提取", file=sys.stderr)
        return {}
    import rvt as _rvt
    try:
        rf = _rvt.RevitFile(rvt_path)
    except Exception as exc:
        if verbose:
            print("[rvt_deep] 打开 RVT 失败：%s" % exc, file=sys.stderr)
        return {}
    # 系统族类型定义集中在 Partitions/19 与 Partitions/21 的特定 gzip member；
    # Partitions/11 混着图例/标记/备注文本，扫它会产生大量噪声（W→消火栓箱等）。
    DEF_STREAMS = ("Partitions/19", "Partitions/21", "Partitions/29")
    names = stream_names or [n for n in rf.stream_names() if n in DEF_STREAMS]
    mapping = {}
    for name in names:
        try:
            raw = rf.read_stream(name)
        except Exception:
            continue
        if not raw or len(raw) < 100:
            continue
        clean = strip_gaps(raw)
        for _off, data in inflate_members(clean):
            strings = _utf16_strings(data, 2)
            for pos, s in strings:
                if not _is_system_type(s):
                    continue
                # 缩写固定在类型名前 85~115 字节（实测各类型 94~100 字节），
                # 窄窗口 + 严格 UTF-16LE 交错，避免抓到二进制噪声字母。
                w0, w1 = max(0, pos - 115), pos - 85
                win = data[w0:w1]
                abbr = None
                for m in re.finditer(rb"(?:[A-Za-z]\x00){1,3}", win):
                    t = m.group(0).decode("utf-16le")
                    if _is_abbr(t):
                        abbr = t
                if abbr:
                    # 同一缩写常有多个候选（W→污水/规划污水系统/设计污水管道）。
                    # 评分选最优：
                    #   1) 排除"规划XX系统"类区域名（不是真正类型）
                    #   2) 去掉"一次/高区"等修饰后与 Revit 属性面板对齐（RG→采暖热水供水）
                    #   3) 同等长度时优先"设计XX管道"这类完整类型名
                    if s.startswith("规划") and "系统" in s:
                        continue
                    core = s
                    for mod in ("一次", "二次", "高区", "低区"):
                        if core.startswith(mod) and len(core) - len(mod) >= 3:
                            core = core[len(mod):]
                            break
                    if abbr in mapping:
                        old = mapping[abbr]
                        # 偏好：完整"设计XX管道" > 短基名；同等取更长的语义完整名
                        old_score = (2 if old.startswith("设计") else 0, len(old))
                        new_score = (2 if core.startswith("设计") else 0, len(core))
                        if new_score <= old_score:
                            continue
                    mapping[abbr] = core
    return mapping


if __name__ == "__main__":
    p = sys.argv[1] if len(sys.argv) > 1 else None
    if not p:
        print("用法: python rvt_deep.py <model.rvt>")
        sys.exit(1)
    print("映射:", extract_system_types(p, verbose=True))
