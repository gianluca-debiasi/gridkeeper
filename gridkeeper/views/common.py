from flask import g, request, session

from .. import core


def pick_grid():
    """Sidebar user and puck filters + 'Select Grid' logic shared by Screening and Acquisition.

    Both pages use the same session keys, so the filters and the selected grid (and hence its box) carry over
    when switching between them.
    Returns (grids_all, users, selected_user, pucks, selected_puck, filtered, grid_or_None)."""
    grids = core.fetch_grids()
    users = ["All"] + sorted({g["author"] for g in grids})
    wanted_grid = request.args.get("grid")
    sel_user = request.args.get("user", session.get("pick_user", "All"))
    if sel_user not in users:
        sel_user = "All"
    # A person's view: their own grids, plus anything stored in their boxes (e.g. moved there by someone else).
    filtered = grids if sel_user == "All" else [
        g for g in grids if g["author"] == sel_user or (core.location_of(g) or ("",))[0] == sel_user]
    # Puck: the grids whose box is stored in it.
    pucks = ["All"] + core.known_pucks()
    sel_puck = request.args.get("puck", session.get("pick_puck", "All"))
    if sel_puck not in pucks:
        sel_puck = "All"
    if sel_puck != "All":
        def in_puck(gr):
            loc = core.location_of(gr)
            return bool(loc) and (core.puck_of(*loc[:2]) or ("",))[0] == sel_puck
        filtered = [gr for gr in filtered if in_puck(gr)]
    # SPA / cryo-ET (set per grid in Vitrification)
    sel_mode = request.args.get("em", session.get("pick_em", "All"))
    if sel_mode not in ("All", *core.MODES):
        sel_mode = "All"
    if sel_mode != "All":
        filtered = [gr for gr in filtered if core.mode_of(core.load_json(gr.get("parameters"), {})) == sel_mode]
    g_mode = sel_mode
    ids = [g["grid_id"] for g in filtered]
    if wanted_grid and wanted_grid not in ids and any(g["grid_id"] == wanted_grid for g in grids):
        sel_user, sel_puck, filtered = "All", "All", grids  # deep link to a grid hidden by the filters
        g_mode = "All"
        ids = [g["grid_id"] for g in filtered]
    if not wanted_grid:
        wanted_grid = session.get("pick_grid")
    grid = None
    if filtered:
        grid = filtered[ids.index(wanted_grid)] if wanted_grid in ids else filtered[0]
        session["pick_grid"] = grid["grid_id"]
    session["pick_user"], session["pick_puck"], session["pick_em"] = sel_user, sel_puck, g_mode
    g.pick_em = g_mode  # for the sidebar filter (kept out of the return value the callers unpack)
    return grids, users, sel_user, pucks, sel_puck, filtered, grid


def box_nav(filtered, grid, all_grids=None):
    """Group the sidebar's grids by physical box, for the clickable grid-box picker.
    Boxes are the ones holding a filtered grid; each is drawn with everything in it (from all_grids).

    Returns {"boxes": [{key, falcon, box, slots, first, count, retired}], "current": box or None,
             "loose": grids with no (unique) box location}."""
    boxes, loose = {}, []
    wanted = {loc[:2] for loc in map(core.location_of, filtered) if loc}
    shown = {g["grid_id"] for g in filtered}
    for gr in (all_grids if all_grids is not None else filtered):
        loc = core.location_of(gr)
        if not loc:
            if gr["grid_id"] in shown:
                loose.append(gr)
            continue
        falcon, box, slot = loc
        if (falcon, box) not in wanted:
            continue
        b = boxes.setdefault((falcon, box), {"key": f"{falcon}-{box}", "falcon": falcon, "box": box, "slots": {}})
        if slot in b["slots"]:  # two grids claim one slot (legacy data): keep both reachable
            if gr["grid_id"] in shown:
                loose.append(gr)
            continue
        b["slots"][slot] = core.slot_entry(gr, loc)
    ordered = [boxes[k] for k in sorted(boxes)]
    for b in ordered:
        b["first"] = b["slots"][min(b["slots"])]["id"]
        b["count"] = len(b["slots"])
        # Every grid in it discarded: the box is finished (hidden by default in the picker).
        b["retired"] = all(s["status"] == "Discarded" for s in b["slots"].values())
    current = None
    if grid:
        current = next((b for b in ordered if any(s["id"] == grid["grid_id"] for s in b["slots"].values())), None)
    return {"boxes": ordered, "current": current, "loose": loose}
