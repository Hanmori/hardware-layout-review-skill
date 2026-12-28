async function layoutBridge(request) {
    const mm = mil => {
        if (!Number.isFinite(mil)) throw Error("坐标或尺寸缺失")
        return Number((mil * 0.0254).toFixed(8))
    }
    const mil = value => value / 0.0254
    const same = (left, right) => JSON.stringify(left) === JSON.stringify(right)
    const sorted = items => items.sort((left, right) => left.id.localeCompare(right.id))
    const xy = item => [mm(item.getState_X()), mm(item.getState_Y())]
    const check = (condition, message) => { if (!condition) throw Error(message) }
    const project = await eda.dmt_Project.getCurrentProjectInfo()
    const active = async () => {
        const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo()
        check(project?.uuid && doc?.uuid && doc.documentType === EDMT_EditorDocumentType.PCB,
              "无活动 PCB")
        check(request.board === project.uuid + "/" + doc.uuid && request.revision,
              "目标工程、PCB 或版本不符")
    }
    const drc = async () => {
        await active()
        const details = await eda.pcb_Drc.check(true, false, true)
        check(Array.isArray(details), "DRC 无结果")
        return details
    }
    const snapshot = async () => {
        await active()
        const parts = []
        for (const part of await eda.pcb_PrimitiveComponent.getAll()) {
            const id = part.getState_PrimitiveId()
            const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id)
            check(Array.isArray(pads), "无法读取器件焊盘 " + id)
            parts.push({id, ref: part.getState_Designator(), xy: xy(part),
                locked: part.getState_PrimitiveLock(), rotation: part.getState_Rotation(),
                side: part.getState_Layer() === EPCB_LayerId.TOP ? "TOP" :
                      part.getState_Layer() === EPCB_LayerId.BOTTOM ? "BOTTOM" : "OTHER",
                footprint: part.getState_Footprint()?.uuid,
                pads: sorted(pads.map(pad => ({id: pad.getState_PrimitiveId(),
                    pin: pad.getState_PadNumber(), net: pad.getState_Net() || "",
                    layer: pad.getState_Layer(), xy: xy(pad)})))})
        }
        const lines = (await eda.pcb_PrimitiveLine.getAll()).filter(line =>
            line.getState_Layer() === EPCB_LayerId.TOP).map(line => ({
                id: line.getState_PrimitiveId(), net: line.getState_Net(),
                start: [mm(line.getState_StartX()), mm(line.getState_StartY())],
                end: [mm(line.getState_EndX()), mm(line.getState_EndY())],
                width: mm(line.getState_LineWidth()), locked: line.getState_PrimitiveLock()}))
        const vias = (await eda.pcb_PrimitiveVia.getAll()).map(via => ({
            id: via.getState_PrimitiveId(), xy: xy(via), net: via.getState_Net(),
            diameter: mm(via.getState_Diameter())}))
        await active()
        return {unit: "mm", board: request.board, revision: request.revision,
                parts: sorted(parts), lines: sorted(lines), vias: sorted(vias)}
    }
    const before = await snapshot()
    const initial = await drc()
    if (request.action === "inspect") return {snapshot: before, drc: initial}
    const plan = request.plan
    const {drc: priorDrc, unconnected, ...baseline} = plan.baseline
    check(request.action === "apply" && request.backup && request.verifiedGeometry === true &&
          !plan.unresolved.length && same(baseline, before) && same(priorDrc, initial),
          "缺备份、几何未核实、存在未解项或快照过期")
    check((plan.stage === "placement" && !plan.routes.length) ||
          (plan.stage === "routing" && !plan.moves.length && plan.routes.length &&
           request.approval?.approved === true && request.approval.userReply?.trim() &&
           plan.layoutId?.length === 64 && request.approval.layoutId === plan.layoutId),
          "布局和布线必须分批，布线需要确认当前布局")
    const moved = [], created = [], changes = new Map()
    const near = (left, right) => left.every((value, index) => Math.abs(value - right[index]) < 0.0001)
    for (const move of plan.moves) {
        const part = before.parts.find(item => item.ref === move.ref)
        check(part && part.locked === false && ["TOP", "BOTTOM"].includes(part.side) &&
              part.side === (move.side ?? "TOP") && same(part.xy, move.from)
              && !changes.has(move.ref), "移动前置条件失败")
        if ("fromRotation" in move || "toRotation" in move) {
            check(move.fromRotation === part.rotation &&
                  [move.fromRotation, move.toRotation].every(angle => [0, 90, 180, 270].includes(angle)),
                  "旋转前置角度不符")
            check(part.pads.length && move.expectedPads?.length === part.pads.length &&
                  new Set(move.expectedPads.map(item => item.pin)).size === part.pads.length &&
                  part.pads.every(pad => move.expectedPads.some(target =>
                      target.pin === pad.pin && target.net === pad.net && target.xy?.length === 2 &&
                      target.xy.every(Number.isFinite))), "旋转缺少预期焊盘")
        }
        changes.set(move.ref, move)
    }
    try {
        for (const move of plan.moves) {
            const part = before.parts.find(item => item.ref === move.ref)
            await active()
            moved.push(part)
            const properties = {x: mil(move.to[0]), y: mil(move.to[1])}
            if ("toRotation" in move) properties.rotation = move.toRotation
            check(await eda.pcb_PrimitiveComponent.modify(part.id, properties), "器件移动或旋转失败")
        }
        const placed = await snapshot()
        const pins = new Map()
        check(placed.parts.length === before.parts.length, "器件数量变化")
        for (const part of placed.parts) {
            const old = before.parts.find(item => item.id === part.id)
            const move = changes.get(part.ref)
            const expected = move?.to || old.xy
            check(near(part.xy, expected) && part.pads.length === old.pads.length &&
                  part.rotation === (move?.toRotation ?? old.rotation) && part.side === old.side &&
                  part.footprint === old.footprint &&
                  part.locked === old.locked && part.ref === old.ref, "器件回读不符")
            for (const pad of part.pads) {
                const previous = old.pads.find(item => item.id === pad.id)
                check(previous && pad.net === previous.net && pad.pin === previous.pin &&
                      pad.layer === previous.layer, "焊盘属性变化异常")
                const targetXY = move?.toRotation !== undefined
                    ? move.expectedPads.find(item => item.pin === pad.pin).xy
                    : previous.xy.map((value, axis) => value + expected[axis] - old.xy[axis])
                check(near(pad.xy, targetXY), "焊盘位置变化异常 " + part.ref + "." + pad.pin)
                pins.set(part.ref + "." + pad.pin, pad)
            }
        }
        for (const route of plan.routes) {
            const first = pins.get(route.from), last = pins.get(route.to)
            check(route.layer === "TOP" && route.width > 0 && route.net &&
                  first.net === route.net && last.net === route.net &&
                  first.layer === EPCB_LayerId.TOP && last.layer === EPCB_LayerId.TOP &&
                  near(first.xy, route.points[0]) && near(last.xy, route.points.at(-1)),
                  "端点、层或网络不一致")
            for (let index = 1; index < route.points.length; index++) {
                await active()
                const start = route.points[index-1], end = route.points[index]
                const line = await eda.pcb_PrimitiveLine.create(route.net, EPCB_LayerId.TOP,
                    ...start.map(mil), ...end.map(mil), mil(route.width), false)
                check(line, "走线失败")
                created.push({id: line.getState_PrimitiveId(), start, end,
                              width: route.width, net: route.net})
            }
        }
        const after = await snapshot()
        check(same(after.parts, placed.parts) && same(after.vias, before.vias) &&
              same(after.lines.filter(line => !created.some(item => line.id === item.id)), before.lines),
              "非目标对象变化")
        for (const item of created) {
            const line = after.lines.find(line => line.id === item.id)
            check(line && near(line.start, item.start) && near(line.end, item.end) &&
                  line.net === item.net && near([line.width], [item.width]), "新增线回读失败")
        }
        const remaining = await drc()
        const matched = initial.slice()
        for (const finding of remaining) {
            const index = matched.findIndex(item => same(finding, item))
            check(index >= 0, "出现新 DRC 或原记录变化")
            matched.splice(index, 1)
        }
        return {snapshot: after, beforeDrc: initial, drc: remaining, saved: false}
    } catch (error) {
        try {
            await active()
            if (created.length) check(await eda.pcb_PrimitiveLine.delete(created.map(item => item.id)),
                                      "删除失败")
            for (const part of moved.reverse()) {
                await active()
                const properties = {x: mil(part.xy[0]), y: mil(part.xy[1])}
                if ("toRotation" in changes.get(part.ref)) properties.rotation = part.rotation
                check(await eda.pcb_PrimitiveComponent.modify(part.id, properties), "复位失败")
            }
            check(same(await snapshot(), before), "快照未复原")
        } catch (recovery) {
            throw Error(String(error) + "。恢复未确认，请恢复副本 " + request.backup)
        }
        throw Error(String(error) + "。已复核所跟踪对象恢复到批前状态")
    }
}
