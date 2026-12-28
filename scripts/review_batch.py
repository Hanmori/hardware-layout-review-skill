"""Compare normalized editor readback to a plan and export local findings."""
import argparse
import csv
import json
import math
from collections import Counter
from pathlib import Path

from layout import check_rows, pinmap, require, vector


def review(batch, after):
    before = batch["baseline"]
    require(all(before[key] == after[key] for key in ("unit", "board", "revision")),
            "非同一板版本或单位")
    findings = []

    def report(location, issue, severity="P1"):
        findings.append([f"CHECK-{len(findings)+1:03}", "改板回读", severity, location, issue,
                         "回读与计划不一致或证据缺失", "停止保存，核对原板和差异并恢复异常变更",
                         "重取快照、核对网表与 DRC", "待确认" if severity == "OBS" else "已确认",
                         "待确认" if severity == "OBS" else "阻断", "计划与回读快照"])

    for item in batch["unresolved"]:
        report(item.get("net", item.get("ref")), item["reason"], "OBS")
    turned = {move["ref"]: move for move in batch["moves"] if "toRotation" in move}
    expected = {entry["ref"]: entry["to"] for entry in batch["moves"]}
    actual = {part["ref"]: part for part in after["parts"]}
    require(len(actual) == len(after["parts"]), "回读有重复位号")
    original = {part["ref"]: part for part in before["parts"]}
    for name in original.keys() ^ actual.keys():
        report(name, "器件增删或位号变化", "P0")
    for name in original.keys() & actual.keys():
        old, new = original[name], actual[name]
        target = old["xy"] if old["locked"] else expected.get(name, old["xy"])
        angle = old.get("rotation") if old["locked"] or name not in turned else turned[name]["toRotation"]
        if new.get("rotation") != angle or math.dist(vector(new["xy"], 2), target) > 0.0001 or any(
                old.get(key) != new.get(key) for key in ("side", "locked", "footprint", "id")):
            report(name, "位置、面、角度、锁定或封装异常")
    old_pins, new_pins = pinmap(before["parts"]), pinmap(after["parts"])
    for key in old_pins.keys() | new_pins.keys():
        if key not in old_pins or key not in new_pins or old_pins[key][:2] != new_pins[key][:2]:
            report(key, "焊盘增删或所属网络变化", "P0")
            continue
        owner, _, point = old_pins[key]
        target = expected.get(owner, original[owner]["xy"])
        wanted = [point[axis] + target[axis] - original[owner]["xy"][axis] for axis in (0, 1)]
        if owner in turned and not original[owner]["locked"]:
            rotated = {owner + "." + pad["pin"]: pad for pad in turned[owner]["expectedPads"]}
            if key not in rotated or rotated[key]["net"] != old_pins[key][1]:
                report(key, "缺少旋转后的同网焊盘目标", "P0")
                continue
            wanted = vector(rotated[key]["xy"], 2)
        if math.dist(wanted, new_pins[key][2]) > 0.0001:
            report(key, "焊盘位置与布局计划不符")
    if before.get("vias", []) != after.get("vias", []):
        report("过孔", "过孔列表发生变化")
    lines = after["lines"].copy()
    for old in before["lines"]:
        if old in lines:
            lines.remove(old)
        else:
            report(old["net"], "原有线段变化")
    for route in batch["routes"]:
        for start, end in zip(route["points"], route["points"][1:]):
            match = next((line for line in lines if line["net"] == route["net"]
                          and abs(line["width"] - route["width"]) < 0.0001
                          and any(math.dist(left, start) < 0.0001 and math.dist(right, end) < 0.0001
                                  for left, right in [(line["start"], line["end"]),
                                                      (line["end"], line["start"])])), None)
            if match:
                lines.remove(match)
            else:
                report(route["net"], f"未找到目标顶层线段 {start} 到 {end}")
    for line in lines:
        report(line["net"], "计划外顶层线段")
    for key in ("drc", "unconnected"):
        if not all(isinstance(snapshot.get(key), list) for snapshot in (before, after)):
            report(key, "缺少前后记录", "OBS")
            continue
        def counts(records):
            return Counter(json.dumps(record, sort_keys=True, ensure_ascii=False) for record in records)
        new = counts(after[key]) - counts(before[key])
        for item, count in new.items():
            report(key, f"新增 {count} 项 {item}")
        if after[key]:
            report(key, f"尚有 {len(after[key])} 项需复核", "OBS")
    if "rowChecks" not in batch:
        report("阻容排布", "旧计划缺少自动对齐检查数据，请重新生成", "OBS")
    else:
        for ref, issue in check_rows(batch["rowChecks"], actual, new_pins):
            report(ref, issue)
    return findings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("-o", type=Path, required=True)
    args = parser.parse_args()
    try:
        require(args.o.resolve() not in (args.batch.resolve(), args.after.resolve()), "禁止覆盖输入")
        findings = review(*(json.loads(path.read_text(encoding="utf-8-sig"))
                            for path in (args.batch, args.after)))
        with args.o.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream)
            writer.writerow("id,区域,严重度,位置,现象,机理,建议,验证,证据状态,放行影响,依据".split(","))
            writer.writerows(findings)
        print(f"局部差异及待确认项 {len(findings)}")
        return 1 if findings else 0
    except (ValueError, TypeError, OSError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
