procedure(hlrScale()
  let((units)
    units = car(axlDBGetDesignUnits())
    cond(
      (units == "millimeters" 1.0)
      (units == "mils" 1.0 / 0.0254)
      (units == "microns" 1000.0)
      (units == "inches" 1.0 / 25.4)
      (t error("Unsupported board units %L" units))
    )
  )
)

procedure(hlrPoint(point factor)
  list(car(point) * factor cadr(point) * factor)
)

procedure(hlrParts()
  let((factor records sym pins)
    factor = 1.0 / hlrScale()
    foreach(comp axlDBGetDesign()->components
      sym = comp->symbol
      when(sym
        pins = nil
        foreach(pin sym->pins
          pins = cons(list(pin->number if(pin->net then pin->net->name else "")
                            hlrPoint(pin->xy factor)) pins)
        )
        records = cons(list(comp->name hlrPoint(sym->xy factor) sym->rotation
                            sym->isMirrored if(axlDBIsFixed(sym) then t else nil) pins) records)
      )
    )
    list(axlCurrentDesign() axlDBGetDesignUnits() records)
  )
)

procedure(hlrSymbol(ref)
  let((comp)
    comp = axlDBFindByName('refdes ref)
    unless(comp && comp->symbol error("Missing symbol %s" ref))
    comp->symbol
  )
)

procedure(hlrCheckPin(ref number netName expected)
  let((sym hit)
    sym = hlrSymbol(ref)
    hit = setof(pin sym->pins pin->number == number)
    unless(length(hit) == 1 && if(car(hit)->net then car(hit)->net->name else "") == netName
           && axlDistance(car(hit)->xy expected) < 0.0001 * hlrScale()
           error("Endpoint changed %s.%s" ref number))
    t
  )
)

procedure(hlrCheckAngle(sym expected)
  let((difference)
    difference = abs(sym->rotation - expected)
    unless(difference < 0.0001 || abs(difference - 360.0) < 0.0001
      error("Unexpected symbol rotation %L vs %L" sym->rotation expected))
  )
)

procedure(hlrEdit(moves routes)
  let((factor sym ref origin dest delta pathObj points width netName made
       initialAngle targetAngle angleDelta expectedPads expectedSide)
    factor = hlrScale()
    foreach(move moves
      ref = car(move)
      sym = hlrSymbol(ref)
      origin = hlrPoint(cadr(move) factor)
      dest = hlrPoint(caddr(move) factor)
      expectedSide = car(last(move))
      unless(member(expectedSide list("TOP" "BOTTOM")) error("Invalid side %s" ref))
      when(if(sym->isMirrored then "BOTTOM" else "TOP") != expectedSide || axlDBIsFixed(sym) || axlDistance(sym->xy origin) >= 0.0001 * factor
        error("Locked, mirrored or stale %s" ref))
      initialAngle = sym->rotation
      targetAngle = initialAngle
      expectedPads = nil
      when(length(move) != 4
        unless(length(move) == 7 error("Invalid move %s" ref))
        hlrCheckAngle(sym nth(3 move))
        targetAngle = nth(4 move)
        expectedPads = nth(5 move)
        unless(expectedPads && length(expectedPads) == length(sym->pins)
          error("Missing expected pads %s" ref))
      )
      unless(axlDistance(sym->xy dest) < 0.0001 * factor
        delta = list(car(dest) - car(sym->xy) cadr(dest) - cadr(sym->xy))
        unless(axlTransformObject(sym ?move delta ?allOrNone t) error("Move failed %s" ref))
        sym = hlrSymbol(ref)
      )
      angleDelta = targetAngle - initialAngle
      when(abs(angleDelta) > 0.0001
        unless(axlTransformObject(sym ?angle angleDelta ?origin sym->xy ?allOrNone t)
          error("Rotate failed %s" ref))
      )
      sym = hlrSymbol(ref)
      when(if(sym->isMirrored then "BOTTOM" else "TOP") != expectedSide || axlDBIsFixed(sym) || axlDistance(sym->xy dest) >= 0.0001 * factor
        error("Verify move %s" ref))
      hlrCheckAngle(sym targetAngle)
      foreach(pad expectedPads
        hlrCheckPin(ref car(pad) cadr(pad) hlrPoint(caddr(pad) factor))
      )
    )
    foreach(route routes
      netName = car(route)
      width = cadr(route) * factor
      points = mapcar(lambda((point) hlrPoint(point factor)) caddr(route))
      unless(width > 0 && length(points) >= 2 error("Invalid route"))
      hlrCheckPin(nth(3 route) nth(4 route) netName car(points))
      hlrCheckPin(nth(5 route) nth(6 route) netName car(last(points)))
      pathObj = axlPathStart(list(car(points)) width)
      foreach(point cdr(points) axlPathLine(pathObj width point))
      made = axlDBCreatePath(pathObj "ETCH/TOP" netName)
      unless(made && car(made) && !cadr(made) error("Path failed or DRC %s" netName))
      foreach(cline car(made)
        unless(cline->net && cline->net->name == netName error("Wrong net %s" netName))
      )
    )
    t
  )
)

procedure(hlrRun(board moves routes layoutApproval @optional (commitBatch nil))
  let((mark result)
    when(routes && (moves || !stringp(layoutApproval) || strlen(layoutApproval) != 64)
      error("Separate batches and confirm current placement before routing"))
    unless(axlCurrentDesign() == board error("Wrong design"))
    mark = axlDBTransactionStart()
    unless(mark error("Transaction unavailable"))
    result = errset(hlrEdit(moves routes) t)
    if(result && car(result) && commitBatch == t then
      unless(axlDBTransactionCommit(mark) error("Commit unconfirmed"))
      "COMMIT_REQUESTED_VERIFY_BOARD"
    else
      unless(axlDBTransactionRollback(mark) error("Rollback unconfirmed"))
      if(result && car(result) then "PREVIEW_ROLLBACK_REQUESTED" else "FAILED_ROLLBACK_REQUESTED")
    )
  )
)
