"""Emit one guarded editor command from a freshly recomputed local batch."""
import argparse
import json
from pathlib import Path

from layout import plan, require


def literal(value):
    if isinstance(value, list):
        return "list(" + " ".join(map(literal, value)) + ")"
    if isinstance(value, str):
        require(not value or value.isprintable(), "标识符包含控制字符")
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def allegro(batch, apply):
    moves = []
    for move in batch["moves"]:
        command = [move["ref"], move["from"], move["to"]]
        if "toRotation" in move or "fromRotation" in move:
            angles = [move["fromRotation"], move["toRotation"]]
            require(all(type(angle) in (int, float) and angle in (0, 90, 180, 270)
                        for angle in angles), "不支持的旋转角度")
            pads = move["expectedPads"]
            require(pads and len({pad["pin"] for pad in pads}) == len(pads), "旋转缺少唯一焊盘")
            command.extend([*angles, [[pad["pin"], pad["net"], pad["xy"]] for pad in pads]])
        side = move.get("side", "TOP")
        require(side in ("TOP", "BOTTOM"), "不支持的器件面")
        command.append(side)
        moves.append(command)
    routes = [[route["net"], route["width"], route["points"],
               *route["from"].rsplit(".", 1), *route["to"].rsplit(".", 1)]
              for route in batch["routes"]]
    arguments = [batch["baseline"]["board"], moves, routes]
    consent = literal(batch["layoutId"]) if routes else "nil"
    return "hlrRun(" + " ".join(map(literal, arguments)) + " " + consent + (" t)" if apply else ")")


def easyeda(request):
    script = Path(__file__).with_name("easyeda.js").read_text(encoding="utf-8")
    return script + "\nreturn await layoutBridge(" + json.dumps(
        request, ensure_ascii=False, allow_nan=False) + ")"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("editor", choices=["allegro", "easyeda"])
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("config", type=Path)
    parser.add_argument("--approval", type=Path, help="布线前用户确认记录")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup", help="已核实的备份文件路径", type=Path)
    args = parser.parse_args()
    try:
        snapshot, config = [json.loads(path.read_text(encoding="utf-8-sig"))
                            for path in (args.snapshot, args.config)]
        approval = json.loads(args.approval.read_text(encoding="utf-8-sig")) if args.approval else None
        batch = plan(snapshot, config, approval)
        require(not batch["unresolved"], "还有未解项，调整范围后重新规划")
        if args.apply:
            require(args.backup and args.backup.is_file() and args.backup.stat().st_size,
                    "生成写命令需有效备份")
        if args.editor == "allegro":
            print(allegro(batch, args.apply))
        else:
            print(easyeda({"action": "apply" if args.apply else "inspect",
                           "board": snapshot["board"], "revision": snapshot["revision"],
                           "plan": batch, "approval": approval, "verifiedGeometry": True, "backup": str(args.backup)}))
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
