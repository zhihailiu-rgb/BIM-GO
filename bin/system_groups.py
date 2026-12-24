"""从 RVT 的 properties.jsonl 重建 MEP 系统连通分组（构件→系统组）。

原理（实测 B4-通风防排烟.rvt 验证）：
  Revit 里同一 MEP 系统的风管/管道通过 Connector.m_arrRefs 首尾相连。
  引擎虽不导出系统分类/名称（计算/显示层），但导出了连接件的引用数组。
  把"构件→相邻构件"当作无向图求连通分量，即可得到系统分组：
  · 3694014(防排烟·黄) 落在 66 构件组；
  · 3697638(进风·蓝)  落在 48 构件组；两组完全不混。

用法:
    python system_groups.py properties.jsonl groups.json
    python system_groups.py properties.jsonl groups.json --anchors 3694014:黄,3697638:蓝

输出 groups.json:
    {
      "groups": [
        {"id":0,"size":66,"members":[...],"anchor":"3694014","name":"防排烟"},
        ...
      ],
      "element_to_group": {"3694014":0, ...}
    }
"""
import json
import sys
from collections import defaultdict


def walk_ids(obj, out):
    """递归收集所有 Identifier.m_id 的整数值。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "Identifier.m_id" and isinstance(v, dict) and "integer" in v:
                out.append(str(v["integer"]))
            else:
                walk_ids(v, out)
    elif isinstance(obj, list):
        for v in obj:
            walk_ids(v, out)


def build_graph(properties_path):
    """从 properties.jsonl 提取 Connector.m_arrRefs 形成无向图。"""
    graph = defaultdict(set)
    with open(properties_path, encoding="utf-8") as fh:
        for line in fh:
            if '"row":"object"' not in line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get("class_name") != "Connector":
                continue
            owner = str(d.get("owner"))
            rec = (d.get("fields") or {}).get("record") or {}
            refs = []
            walk_ids(rec.get("Connector.m_arrRefs", {}), refs)
            for r in refs:
                if r != owner:
                    graph[owner].add(r)
                    graph[r]  # 确保邻居节点存在
    return graph


def connected_components(graph):
    seen = set()
    comps = []
    for node in list(graph.keys()):
        if node in seen:
            continue
        stack, comp = [node], set()
        while stack:
            x = stack.pop()
            if x in comp:
                continue
            comp.add(x)
            seen.add(x)
            stack.extend(graph.get(x, set()) - comp)
        comps.append(comp)
    comps.sort(key=len, reverse=True)
    return comps


def main():
    if len(sys.argv) < 3:
        print("usage: system_groups.py <properties.jsonl> <groups.json> [--anchors id:name,id:name]",
              file=sys.stderr)
        sys.exit(2)
    src, dst = sys.argv[1], sys.argv[2]
    anchors = {}
    if "--anchors" in sys.argv:
        spec = sys.argv[sys.argv.index("--anchors") + 1]
        for item in spec.split(","):
            if ":" in item:
                eid, name = item.split(":", 1)
                anchors[eid.strip()] = name.strip()

    graph = build_graph(src)
    comps = connected_components(graph)
    groups = []
    element_to_group = {}
    for i, comp in enumerate(comps):
        anchor = next((eid for eid in comp if eid in anchors), None)
        groups.append({
            "id": i,
            "size": len(comp),
            "members": sorted(comp),
            "anchor": anchor,
            "name": anchors.get(anchor, "系统组" + str(i)) if anchor else "系统组" + str(i),
        })
        for eid in comp:
            element_to_group[eid] = i

    out = {"groups": groups, "element_to_group": element_to_group,
           "_source": src, "_note": "构件按 Connector 连接关系聚类得到的 MEP 系统分组"}
    with open(dst, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)

    print("系统分组数:", len(groups))
    for g in groups:
        print("  组%d: %d个构件, 锚点=%s, 名称=%s" %
              (g["id"], g["size"], g["anchor"], g["name"]))


if __name__ == "__main__":
    main()
