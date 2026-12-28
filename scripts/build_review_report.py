#!/usr/bin/env python3
"""从 CSV 生成评审记录。缺省只做局部评审，字段与覆盖清单见 references/report-template.md。"""

from __future__ import annotations

import argparse
import csv
import datetime as _dt
import json
import sys
from pathlib import Path

COLUMN_ALIASES = {
    "id": ["id", "编号", "序号"],
    "area": ["区域", "模块", "类别", "area"],
    "severity": ["严重度", "级别", "等级", "severity"],
    "location": ["位置", "定位", "位号", "location"],
    "phenomenon": ["现象", "问题", "描述", "phenomenon", "issue"],
    "mechanism": ["机理", "原因", "根因", "mechanism", "cause"],
    "advice": ["建议", "改法", "建议改法", "建议修改", "suggestion", "advice"],
    "verify": ["验证", "验证方法", "verification", "verify"],
    "evidence": ["证据状态", "evidence"],
    "impact": ["放行影响", "impact"],
    "owner": ["责任人", "owner"],
    "source": ["依据", "source"],
    "accept": ["书面接受", "acceptance"],
}

SEVERITY_ORDER = ["P0", "P1", "P2", "OBS"]
SEVERITY_LABEL = {
    "P0": "P0 阻断",
    "P1": "P1 重要",
    "P2": "P2 优化",
    "OBS": "观察项",
}


def normalize_severity(raw: str) -> str:
    text = (raw or "").strip().upper()
    aliases = {
        "P0": {"P0", "0", "阻断", "P0 阻断", "严重", "BLOCKER"},
        "P1": {"P1", "1", "重要", "P1 重要", "MAJOR"},
        "P2": {"P2", "2", "优化", "P2 优化", "建议", "MINOR"},
        "OBS": {"OBS", "观察项", "观察", "待确认"},
    }
    for level, names in aliases.items():
        if text in names:
            return level
    raise ValueError(f"未知严重度 {raw!r}")


def read_findings(path):
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        fields = reader.fieldnames or []
        mapping = {}
        for field in fields:
            for key, aliases in COLUMN_ALIASES.items():
                if field.strip().lower() in aliases:
                    if key in mapping:
                        raise ValueError(f"重复列 {field}")
                    mapping[key] = field
        if not {"severity", "phenomenon"} <= mapping.keys():
            raise ValueError("缺少严重度或现象列")
        rows, ids = [], set()
        for raw in reader:
            if None in raw or None in raw.values():
                raise ValueError(f"第 {reader.line_num} 行列数错误")
            row = {key: raw.get(mapping.get(key), "").strip() for key in COLUMN_ALIASES}
            if not row["phenomenon"]:
                raise ValueError(f"第 {reader.line_num} 行缺少现象")
            level = row["severity"]
            row["severity"] = normalize_severity(level)
            row["id"] = row["id"] or f"ROW-{reader.line_num}"
            if row["id"] in ids:
                raise ValueError(f"重复编号 {row['id']}")
            ids.add(row["id"])
            row["evidence"] = row["evidence"] or "待确认"
            row["impact"] = row["impact"] or "待确认"
            if row["evidence"] not in ("待确认", "已确认", "高度疑似") or row["impact"] not in (
                "待确认", "阻断", "有条件", "不影响"
            ) or (level == "待确认" and row["evidence"] != "待确认"):
                raise ValueError(f"第 {reader.line_num} 行证据或影响值错误")
            rows.append(row)
    return rows


def sort_rows(rows):
    return sorted(rows, key=lambda r: SEVERITY_ORDER.index(r["severity"]))


def check_planes(coverage):
    layers = coverage.get("铜层顺序")
    planes = coverage.get("逐层铺铜")
    if (not isinstance(layers, list) or not layers
            or not all(isinstance(name, str) and name.strip() for name in layers)
            or len(set(layers)) != len(layers) or not isinstance(planes, dict)):
        return ["铜层顺序及逐层铺铜记录"]
    missing = []
    for name in layers:
        record = planes.get(name)
        if not isinstance(record, dict):
            missing.append(name + " 缺铺铜回读")
            continue
        purpose = record.get("用途")
        valid = (purpose in ("信号", "地", "电源", "混合")
                 and record.get("地铜覆盖") == "全部可铺区"
                 and record.get("连通") == "通过"
                 and all(isinstance(record.get(key), str)
                         and record[key].strip() not in ("", "-", "—", "待确认", "TODO")
                         for key in ("地网", "依据")))
        if purpose in ("电源", "混合"):
            valid = valid and record.get("电源优先") == "通过"
        if not valid:
            missing.append(name + " 铺铜待复核")
    return missing


def conclusion(rows, args, coverage):
    if any(row["evidence"] == "已确认" and
           (row["severity"] == "P0" or row["impact"] == "阻断") for row in rows):
        return "**不建议投板**", "存在已确认阻断项，修改并复核后再评审。"
    if args.depth in ("局部", "A"):
        return "**仅完成局部或快速评审**", "仅适用于已检查的对象，不能据此放行整板。"
    checks = ["网表", "DRC", "结构", "安规", "电源", "信号", "制造", "出图"]
    if args.depth == "C":
        checks += ["装配", "治具", "试产", "实测"]
    missing = check_planes(coverage)
    if not args.rev or coverage.get("版本") != args.rev or coverage.get("项目") != args.project:
        missing.append("项目及版本匹配")
    for key in checks:
        record = coverage.get(key)
        if (not isinstance(record, dict) or record.get("状态") not in
                (["通过"] if key in ("网表", "DRC") else ["通过", "不适用"])
                or not isinstance(record.get("依据"), str)
                or record["依据"].strip() in ("", "—", "-", "待确认", "TODO")):
            missing.append(key)
    conditional = False
    for row in rows:
        if (row["evidence"] != "已确认" or row["impact"] == "待确认" or
                any(not row[key] for key in ("source", "location", "mechanism", "advice", "verify"))):
            missing.append(row["id"])
        elif row["severity"] == "P1" or row["impact"] == "有条件":
            conditional = True
            if any(row[key] in ("", "—", "-", "待确认", "TODO") for key in ("owner", "accept")):
                missing.append(row["id"] + " 书面接受")
    if missing:
        return "**资料不足，暂缓判断**", "需补充或复核 " + "、".join(missing)
    note = "依据所列记录给出样板建议，量产另行审批。"
    return ("**有条件投板**" if conditional else "**建议投板**"), note


def esc(text: str) -> str:
    return (text or "—").replace("|", "\\|").replace("\n", " ")


def render(rows, args, source_name):
    rows = sort_rows(rows)
    counts = {sev: sum(1 for r in rows if r["severity"] == sev) for sev in SEVERITY_ORDER}
    verdict, note = conclusion(rows, args, args.coverage)
    total = len(rows)

    out = []
    out.append(f"# {args.project} {args.rev} · Layout 评审报告".replace("  ", " ").strip())
    out.append("")
    out.append("| 项目 | 内容 |")
    out.append("| --- | --- |")
    out.append(f"| 评审对象 | {esc(args.project)} / {esc(args.rev)} |")
    out.append(f"| 评审深度 | {esc(args.depth)} |")
    out.append(f"| 评审日期 | {args.date} |")
    out.append(f"| 评审人 | {esc(args.reviewer)} |")
    out.append(f"| 问题来源 | {esc(source_name)} |")
    out.append(f"| 问题总数 | {total} |")
    out.append("")

    out.append("## 1 评审结论")
    out.append("")
    out.append(verdict)
    out.append("")
    out.append(note)
    out.append("")
    out.append("| 级别 | 数量 | 处理要求 |")
    out.append("| --- | --- | --- |")
    requirement = {
        "P0": "改完并复核才能投板",
        "P1": "投板前修改或书面接受风险",
        "P2": "排入下一版",
        "OBS": "记录，待资料补充后判定",
    }
    for sev in SEVERITY_ORDER:
        out.append(f"| {SEVERITY_LABEL[sev]} | {counts[sev]} | {requirement[sev]} |")
    out.append("")

    out.append("## 2 问题总览")
    out.append("")
    out.append("| 编号 | 区域 | 级别 | 位置 | 问题 |")
    out.append("| --- | --- | --- | --- | --- |")
    for r in rows:
        out.append(
            f"| {esc(r['id'])} | {esc(r['area'])} | {r['severity'] if r['severity'] != 'OBS' else '观察'} "
            f"| {esc(r['location'])} | {esc(r['phenomenon'])} |"
        )
    out.append("")

    out.extend(["## 3 评审覆盖与板级依据", ""])
    planes = args.coverage.get("逐层铺铜")
    if isinstance(planes, dict):
        for name, record in planes.items():
            if isinstance(record, dict):
                out.append(f"- {esc(name)}　{esc(json.dumps(record, ensure_ascii=False))}")
    for key, record in args.coverage.items():
        if key == "逐层铺铜":
            continue
        if isinstance(record, dict):
            out.append(f"- {esc(key)}　{record.get('状态', '待确认')}　{record.get('依据', '')}")
    out.extend(["", "## 4 问题与闭环记录", ""])
    for row in rows:
        out.extend([f"### {row['id']} {esc(row['phenomenon'])}", ""])
        for key, aliases in COLUMN_ALIASES.items():
            if key not in ("id", "phenomenon"):
                out.append(f"- **{aliases[0]}**　{esc(row[key])}")
        out.append("")
    out.extend(["## 5 范围声明", "", esc(args.scope),
                "未记录的项目视为未核实。回板后仍需按验证计划实测。"])
    return "\n".join(out), counts, total


def main(argv=None):
    parser = argparse.ArgumentParser(description="把评审问题 CSV 渲染成 Markdown 评审报告")
    parser.add_argument("csv", help="问题清单 CSV 路径")
    parser.add_argument("-o", "--output", default="review.md", help="输出 Markdown 路径（默认 review.md）")
    parser.add_argument("--project", default="硬件设计", help="项目/板卡名称")
    parser.add_argument("--rev", default="", help="版本号，例如 V1.2")
    parser.add_argument("--reviewer", default="硬件评审", help="评审人")
    parser.add_argument("--depth", choices=["局部", "A", "B", "C"], default="局部")
    parser.add_argument("--scope", default="仅所列资料")
    parser.add_argument("--coverage", type=Path, help="项目覆盖 JSON")
    parser.add_argument("--date", default=_dt.date.today().isoformat(), help="评审日期，默认今天")
    args = parser.parse_args(argv)

    source = Path(args.csv)
    if not source.is_file():
        raise SystemExit(f"找不到 CSV：{source}")

    out_path = Path(args.output)
    try:
        if out_path.resolve() in {item.resolve() for item in (source, args.coverage) if item}:
            raise ValueError("报告不能覆盖输入")
        rows = read_findings(source)
        args.coverage = json.loads(args.coverage.read_text(encoding="utf-8-sig")) if args.coverage else {}
        if not isinstance(args.coverage, dict):
            raise ValueError("覆盖清单必须是 JSON 对象")
        text, counts, total = render(rows, args, source.name)
    except (ValueError, OSError, csv.Error) as error:
        parser.error(str(error))
    out_path.write_text(text, encoding="utf-8")

    print(f"已生成：{out_path.resolve()}")
    print(f"问题总数 {total}｜P0 {counts['P0']}｜P1 {counts['P1']}｜P2 {counts['P2']}｜观察 {counts['OBS']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
