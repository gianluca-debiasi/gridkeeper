# GridKeeper for a multi-lab core facility: plan

Status: decisions taken (see the end); being built.

## Goal

One GridKeeper instance runs a core facility used by several labs.

- Labs cannot see each other's grid **content**. They can only see that a grid exists, and its ID.
- The facility allocates a **set of pucks to each lab**. A lab can allocate **individual pucks to its users**.
- Users can only put boxes into pucks of their own lab (and, for a personal puck, only their own).

## How it works today (what changes)

| Area | Today | Problem for a facility |
|---|---|---|
| Visibility | Every signed-in user sees every grid (read-only if not theirs) | Lab content is visible facility-wide |
| Roles | `user` or `admin` | No lab manager; admin is all-or-nothing |
| Pucks | Belong to nobody; anyone can drag any box anywhere | No allocation, no placement rules |
| Images | `/images/<grid>/<file>` served to any signed-in user | Anyone who knows or guesses a path can open it |
| Presets | Private or "shared" with everyone | "Everyone" should mean "my lab" |
| Analysis, search, suggestions, exports | Use every grid | Would leak other labs' conditions |
| Grid IDs | `<initials>-<box>-<slot>`; initials must be unique | Fine, if initials are unique facility-wide |

## Data model

New table, plus a few columns on existing tables. The migration puts everything that exists into one default lab, so a
single-lab install keeps working exactly as now, and the lab UI stays hidden while there is only one lab.

```
labs        (id, name, code UNIQUE, color, created_at)
users       + lab_id → labs.id                      -- one lab per user (see question 1)
            role: 'member' | 'lab_manager' | 'facility_admin'
grids       + lab_id → labs.id                      -- set from the owner when created; stays with the lab
                                                    --   if the person leaves
pucks       + lab_id → labs.id (NULL = unallocated, facility only)
            + user_id → users.id (NULL = shared by the lab)
falcons     + lab_id
presets     shared = 1 now means "shared with my lab"
audit_log   + lab_id (so a lab manager can read their lab's history)
```

Racks stay facility-wide: they are the facility's dewars. Pucks inside a rack can belong to different labs.

## Who sees what

One central rule, used by every query and every page. No view decides visibility on its own.

| Viewer → grid | Own lab | Other lab | Unallocated |
|---|---|---|---|
| Member | Full content; edit own grids | **ID and existence only** | n/a |
| Lab manager | Full content; edit all of the lab's grids | ID and existence only | n/a |
| Facility admin | Full content (see question 2) | Full content (see question 2) | Full |

"ID and existence only" means:

- **Puck Inventory:** other labs' pucks appear in the racks with the lab's colour and code. Their boxes show box ID and
  occupancy only. Grid positions show grid IDs, with no sample, status colour, tooltip content, or click-through.
- **Grid Inventory, Analysis, search, suggestions, exports, "copy from grid":** other labs' grids are simply absent.
- **Slot conflicts and Dataset IDs:** a message may say "slot taken by XY-3-2", but never what is in it.
- **Direct URLs:** for another lab's grid (Screening, Acquisition, images, inspector, history, Excel export of a
  selection), the server answers 404, as if the grid didn't exist. 403 would also confirm that the ID exists, but
  the ID is visible anyway, so either works. I'd use 404.

### Enforcement

- `core.fetch_grids()` gains a scope: by default it returns only grids the current user may read. A separate
  `fetch_grid_stubs()` returns `{grid_id, lab, box, slot, puck}` for any lab, and is the only thing the puck views get
  for foreign grids. The redaction then happens in one place, not in each template.
- The image routes check that the grid in the path is readable before sending a file.
- Every endpoint that writes checks the same rule (`can_edit`) plus the new puck rule (below).
- A **leak test suite**: create a grid in lab B with a unique secret string in every field (sample, buffer, notes,
  session paths, image name). Then, signed in as lab A, request every page, JSON endpoint and export, and assert the
  secret never appears. New pages get covered automatically because the test walks the app's URL map.

## Puck allocation and placement

- The **facility admin** allocates pucks to labs (Admin → Racks & Pucks gains a "Lab" column, and the puck colour
  defaults to the lab colour). A puck can only change lab while it is empty.
- A **lab manager** assigns their lab's pucks to individual members, or leaves them shared within the lab.
- **Placement rule (server-side, in the box-move endpoint):** a user may put a box into a puck when:
  1. the puck belongs to the user's lab, **and**
  2. the puck is shared, or assigned to them, or they are a lab manager, **and**
  3. the box belongs to the user's lab.

  Otherwise the move is refused with a clear message. The facility admin may move anything; moving one lab's box into
  another lab's puck stays forbidden even for them, unless the puck is re-allocated first.
- **In the UI:** pucks you can't use are drawn dimmed with a 🔒 and the owning lab's code. Dragging a box over them
  shows "Lab X's puck" and the drop is refused before anything is sent. The rack tabs and puck list can be filtered
  to "My pucks / My lab / All".

## Roles and admin pages

- **Facility admin** (core staff): labs, lab managers, racks, puck allocation, the grid type catalog, site appearance,
  and the facility-wide audit log.
- **Lab manager:** their lab's members (invite, reset password, deactivate), puck assignment to members, and the
  lab's audit log.
- **Member:** as today.

The current Admin page splits into **Facility** (facility admin only) and **My Lab** (lab managers).

## Grid IDs

Keep `<initials>-<box>-<slot>`, but make initials unique across the facility (checked when an account is created).
This keeps IDs short, and existing IDs never change. Alternative: prefix with the lab code (`SMI.GD-1-2`). That's
safer if initials collide often, but it means longer IDs and a one-time rename (question 4).

## Facility statistics

The facility admin gets a small page: pucks allocated and used per lab, grids per lab, datasets collected per lab and
month. These are counts only, no content, so they can be shown to lab managers for their own lab too.

## Phases

Each phase ends with the test suite green and the app usable.

1. **Labs in the data model.** Migration, default lab, roles, single-lab mode unchanged. Tests for the migration.
2. **Visibility.** Central scope and stubs, image route checks, every view moved over, and the leak test suite.
   This is the biggest and most important phase.
3. **Puck allocation and placement rules.** Admin allocation, lab manager assignment, server-side rule, locked pucks
   in the Puck Inventory.
4. **Lab manager pages.** My Lab admin, lab-scoped presets sharing, lab audit log.
5. **Facility statistics** and polish (lab colours throughout, "My pucks" filters).

## Decisions (answers to the open questions)

0. **Lab names:** a lab is called after its PI and always written "‹Surname› Lab" (e.g. Smith Lab). The admin enters
   only the surname; the short code on pucks defaults to it (SMITH). The lab an upgrade creates is "Main Lab" until it
   is renamed.

1. **Several labs per person**, but only a facility admin decides who is in which lab. A person in two labs picks the
   lab they are working for in the sidebar; new grids go to that lab.
2. **Facility admins see everything.** A group admin can switch on **"Hide from other labs"**: other labs then don't
   even see the lab's grid IDs (a box shows as occupied and locked). Facility admins still see everything.
3. **Within a lab**, members see each other's grids (read-only unless they are the owner or a group admin).
4. **Grid IDs stay** `<initials>-<box>-<slot>`. Every grid also gets a permanent **unique ID** (10 characters, e.g.
   `3F9A1C2B77`) that never changes and can't clash. It stays in the background: not shown in the app or in exports.
5. **Pucks:** a puck is **general** (no lab: any lab may use it), **shared by a lab** (any member of that lab), or
   **assigned to a person** (only them and their lab's group admins). Third parties never see grid content.
6. **Other labs' boxes** show grid IDs only.
7. **Leaving a lab** changes nothing: the grids stay with the lab, and their owner keeps seeing them. (A reminder
   system can come later.)
8. **Roles:** facility admin (`admin`, everything), **group admin** (per lab: edits all of the lab's grids, assigns
   the lab's pucks to members, sets the lab's visibility), member.
