"""
Matters: where each one stands, the chain it is part of, and the diagram of them all.

A matter is a ``Project`` row with ``is_matter`` set (see the model), so its
sessions are bookings like any project's. What is its own is the rule for its
status, which is date arithmetic over those bookings - hence a module of its
own, like app/projects/slots.py.

**The status rule.** A matter is OK when any one of these holds, and needs
attention otherwise:

- it has enough sessions planned - done plus booked from today on (neither done
  nor failed) is at least ``sessions_needed``;
- it is postponed: ``postponed_until`` is later than today;
- it waits for another matter that is still open.

A matter marked done is neither: its status is "done".

**Close?** A matter put off to a later day for the third time
(``CLOSE_AFTER_POSTPONES``) carries a "Close?" badge wherever it is shown, until
it is done: put off that often, it may be better closed than kept. Each
postponement to a later day than the one before counts (``postpone``); bringing
it back, or moving the day earlier, does not.

**The last session.** Ticking off a matter's session with nothing open booked
after it (``last_session_offer``) asks what next: the matter is done, it needs
more sessions, or neither - only the session is ticked.
"""

from datetime import datetime, timezone

from sqlalchemy import func
from flask import url_for

from ..extensions import db
from ..models import Project, ProjectDaySlot, ProjectTimeEntry
from ..projects.slots import credit_session, meet_deadline, today_local
from ..time_tracking.service import app_timezone, ensure_utc, entry_elapsed_seconds

STATUS_OK = "ok"
STATUS_ATTENTION = "attention"
STATUS_DONE = "done"
STATUS_LABELS = {STATUS_OK: "OK", STATUS_ATTENTION: "Needs attention", STATUS_DONE: "Done"}

SESSIONS_NEEDED_MAX = 99
# From this many postponements on, a matter asks whether to close it.
CLOSE_AFTER_POSTPONES = 3
TITLE_MAX_LENGTH = 150

# The diagram's grid, in pixels, the way the Projects page's waiting diagram
# has it: every card one size, so the server places them all.
NODE_WIDTH = 250
NODE_HEIGHT = 62
COLUMN_GAP = 72
ROW_GAP = 14
TREE_GAP = 30


def day_label(day):
    """"Mon 12 Jan" - a weekday says more than a year when it is weeks away."""
    return f"{day.strftime('%a')} {day.day} {day.strftime('%b')}"


def session_counts(matter_ids, today=None):
    """``{matter_id: (done, upcoming)}``: done bookings ever, and still to come.

    Still to come is booked for today or later, neither done nor failed - a
    session missed on a day gone by is neither, and counts for nothing.
    """
    today = today or today_local()
    counts = {matter_id: [0, 0] for matter_id in matter_ids}
    if not counts:
        return {}
    rows = (
        db.session.query(ProjectDaySlot.project_id, ProjectDaySlot.slot_date, ProjectDaySlot.is_done, ProjectDaySlot.is_failed)
        .filter(ProjectDaySlot.project_id.in_(list(counts)))
        .all()
    )
    for project_id, slot_date, is_done, is_failed in rows:
        if is_done:
            counts[project_id][0] += 1
        elif not is_failed and slot_date >= today:
            counts[project_id][1] += 1
    return {matter_id: tuple(value) for matter_id, value in counts.items()}


def past_sessions(matter, today=None):
    """``[(booking, state)]`` of the sessions that are over, the latest first.

    The state is "done", "failed" (marked so) or "missed" (its day went by and
    it was never ticked). Only the done ones count towards the sessions needed.
    """
    today = today or today_local()
    sessions = []
    for booking in sorted(matter.day_slots, key=lambda entry: (entry.slot_date, entry.slot), reverse=True):
        if booking.is_done:
            sessions.append((booking, "done"))
        elif booking.is_failed:
            sessions.append((booking, "failed"))
        elif booking.slot_date < today:
            sessions.append((booking, "missed"))
    return sessions


def postpone(matter, until, today=None):
    """Put the matter off until ``until`` (None stops postponing it).

    A postponement counts when it puts the matter off to a later day than it
    stood on before: a new one, or one moved further out. Bringing the matter
    back, or moving the day nearer, is no postponement.
    """
    today = today or today_local()
    current = matter.postponed_until if matter.postponed_until is not None and matter.postponed_until > today else today
    if until is not None and until > current:
        matter.postpone_count = (matter.postpone_count or 0) + 1
    matter.postponed_until = until


def suggests_close(matter):
    """Open and postponed often enough to ask whether to close it."""
    return not is_done(matter) and (matter.postpone_count or 0) >= CLOSE_AFTER_POSTPONES


def is_done(matter):
    return matter.done_at is not None


def last_session_offer(booking, today=None):
    """What to ask once ``booking``, a matter's session, is ticked done, or None.

    Asked when it is the last one planned: no session of the matter after its
    day, from today on, is still open (neither done nor failed). Then the
    matter is done, or needs more sessions, or neither. Also asked of a session
    about to be ticked (the matter page asks first): ``sessions_done`` counts
    ``booking`` as done either way. None for a project's session, a failed
    one, or a matter already done.
    """
    if booking is None or booking.is_failed:
        return None
    matter = booking.project
    if matter is None or not matter.is_matter or is_done(matter):
        return None
    today = today or today_local()
    # Queried rather than read off ``matter.day_slots``, which a block freed in
    # the same request may still hold.
    bookings = ProjectDaySlot.query.filter_by(project_id=matter.id).all()
    for other in bookings:
        if (
            other.id != booking.id
            and other.slot_date > booking.slot_date
            and other.slot_date >= today
            and not other.is_done
            and not other.is_failed
        ):
            return None
    done = sum(1 for other in bookings if other.is_done or other.id == booking.id)
    needed = matter.sessions_needed or 1
    return {
        "matter_id": matter.id,
        "title": matter.title,
        "sessions_done": done,
        "sessions_needed": needed,
        "enough": done >= needed,
        "url": url_for("matters.matter_detail", matter_id=matter.id),
    }


def waits_for_open(matter):
    """The open matter this one waits for, or None.

    Waiting for one that is done (or archived, or gone) is waiting for nothing:
    it no longer makes the matter OK, though the link stays for the chain.
    """
    target = matter.waiting_for
    if target is None or target.is_archived or target.done_at is not None:
        return None
    return target


def matter_state(matter, counts=None, today=None):
    """Where one matter stands: its sessions, its status and why.

    ``counts`` is ``session_counts``' answer, when the caller already has it
    for many matters at once.
    """
    today = today or today_local()
    if counts is None or matter.id not in counts:
        counts = session_counts([matter.id], today)
    done, upcoming = counts.get(matter.id, (0, 0))
    needed = max(1, matter.sessions_needed or 1)
    planned = done + upcoming
    blocker = waits_for_open(matter)
    postponed = matter.postponed_until is not None and matter.postponed_until > today
    enough = planned >= needed

    if is_done(matter):
        status = STATUS_DONE
        done_day = ensure_utc(matter.done_at).astimezone(app_timezone()).date()
        reason = f"done {day_label(done_day)}"
    elif blocker is not None:
        status, reason = STATUS_OK, f"waiting for {blocker.title}"
    elif postponed:
        status, reason = STATUS_OK, f"postponed until {day_label(matter.postponed_until)}"
    elif enough:
        status, reason = STATUS_OK, f"{planned} of {needed} planned"
    else:
        status = STATUS_ATTENTION
        reason = f"{planned} of {needed} session{'s' if needed != 1 else ''} planned"

    # What else the home widget says about one that needs attention.
    # The deadline is one of them, kept apart too so the widget can draw it in red.
    notes = []
    deadline_note = ""
    if status == STATUS_ATTENTION:
        if matter.session_deadline is not None:
            days = (matter.session_deadline - today).days
            when = "today" if days == 0 else (f"in {days} days" if days > 0 else f"{-days} days ago")
            deadline_note = f"deadline {day_label(matter.session_deadline)}, {when}"
            notes.append(deadline_note)
        if matter.postponed_until is not None and matter.postponed_until <= today:
            notes.append(f"postponement ended {day_label(matter.postponed_until)}")
        held = [other for other in matter.waited_on_by if other.is_matter and not is_done(other)]
        if held:
            notes.append(f"{len(held)} matter{'s wait' if len(held) != 1 else ' waits'} for it")

    return {
        "status": status,
        "status_label": STATUS_LABELS[status],
        "reason": reason,
        "notes": notes,
        "deadline_note": deadline_note,
        "sessions_done": done,
        "sessions_upcoming": upcoming,
        "sessions_planned": planned,
        "sessions_needed": needed,
        "has_enough": enough,
        "is_postponed": postponed,
        "waiting_for": blocker,
        "postpone_count": matter.postpone_count or 0,
        # Postponed CLOSE_AFTER_POSTPONES times or more: the "Close?" badge.
        "suggests_close": suggests_close(matter),
    }


def open_matters(user_id):
    return (
        Project.query.filter_by(user_id=user_id, is_matter=True, is_archived=False)
        .order_by(func.lower(Project.title).asc())
        .all()
    )


def done_matters(user_id):
    return (
        Project.query.filter(Project.user_id == user_id, Project.is_matter.is_(True), Project.done_at.isnot(None))
        .order_by(Project.done_at.desc())
        .all()
    )


def states_for(matters, today=None):
    today = today or today_local()
    counts = session_counts([matter.id for matter in matters], today)
    return {matter.id: matter_state(matter, counts, today) for matter in matters}


def matters_needing_attention(user_id, today=None):
    """``[(matter, state)]`` for every open matter that needs attention.

    The nearest deadline first, then the ones without one, by title.
    """
    today = today or today_local()
    matters = open_matters(user_id)
    states = states_for(matters, today)
    found = [(matter, states[matter.id]) for matter in matters if states[matter.id]["status"] == STATUS_ATTENTION]
    found.sort(key=lambda pair: (pair[0].session_deadline is None, pair[0].session_deadline or today))
    return found


def chain(matter):
    """``(before, after)``: the matters before this one in its chain, and after.

    Before is what it waits for, and what that waits for, the furthest first.
    After is every matter waiting on it, down the line, in the order a reader
    would walk them. A loop never gets in (``set_waiting_for`` refuses one),
    but a matter is never listed twice even if one did.
    """
    seen = {matter.id}
    before = []
    current = matter.waiting_for
    while current is not None and current.id not in seen and current.is_matter:
        seen.add(current.id)
        before.append(current)
        current = current.waiting_for
    before.reverse()

    after = []

    def walk(node):
        for child in sorted(node.waited_on_by, key=lambda other: other.title.lower()):
            if child.is_matter and child.id not in seen:
                seen.add(child.id)
                after.append(child)
                walk(child)

    walk(matter)
    return before, after


def waits_on(matter_id, target_id, links):
    """Whether ``target_id`` already waits on ``matter_id`` down some chain."""
    seen = set()
    current = target_id
    while current is not None and current not in seen:
        if current == matter_id:
            return True
        seen.add(current)
        current = links.get(current)
    return False


def waiting_links(user_id):
    return dict(
        db.session.query(Project.id, Project.waiting_for_project_id).filter(Project.user_id == user_id).all()
    )


def waiting_choices(matter):
    """The matters this one could wait for: open ones that do not wait on it."""
    links = waiting_links(matter.user_id)
    return [
        candidate
        for candidate in open_matters(matter.user_id)
        if candidate.id != matter.id and not waits_on(matter.id, candidate.id, links)
    ]


def tracked_time(matter, limit=5):
    """``(total_seconds, entries)``: everything timed on the matter, the latest first."""
    entries = (
        ProjectTimeEntry.query.filter_by(project_id=matter.id)
        .order_by(ProjectTimeEntry.started_at.desc())
        .all()
    )
    total = sum(entry_elapsed_seconds(entry) for entry in entries)
    return total, entries[:limit]


def duration_label(seconds):
    """"2 h 10 min", "35 min", "0 min"."""
    minutes = int(seconds or 0) // 60
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    return f"{minutes} min"


def mark_done(matter, today=None):
    """Close the matter: its session today is ticked done, its later ones let go.

    Marking it done is what finishing it in today's session looks like, so
    today's blocks of it turn green (``Done``) wherever they show - Home, the
    schedule - unless they failed. Its sessions on later days have nothing left
    to do: they are deleted, which frees their blocks. Returns
    ``(ticked, freed)``: how many of today's sessions were ticked, and how many
    later ones were let go. The caller commits.
    """
    matter.done_at = datetime.now(timezone.utc)
    matter.is_archived = True
    to_tick, to_free = done_effects(matter, today)
    for booking in to_tick:
        booking.is_done = True
        meet_deadline(booking)
        credit_session(booking)
    for booking in to_free:
        db.session.delete(booking)
    return len(to_tick), len(to_free)


def done_effects(matter, today=None):
    """What marking the matter done would do to its sessions: ``(to_tick, to_free)``.

    Today's sessions neither done nor failed get ticked; the ones on later days
    not done get deleted. Shared by ``mark_done`` and the warning before it.
    """
    today = today or today_local()
    to_tick = [
        booking
        for booking in ProjectDaySlot.query.filter_by(project_id=matter.id, slot_date=today)
        .order_by(ProjectDaySlot.slot)
        .all()
        if not booking.is_done and not booking.is_failed
    ]
    to_free = (
        ProjectDaySlot.query.filter(
            ProjectDaySlot.project_id == matter.id,
            ProjectDaySlot.slot_date > today,
            ProjectDaySlot.is_done.is_(False),
        )
        .order_by(ProjectDaySlot.slot_date, ProjectDaySlot.slot)
        .all()
    )
    return to_tick, to_free


def done_warning(matter, today=None):
    """What to warn about before marking the matter done, or None when no session changes.

    ``{"tick": [...], "free": [...]}``, each entry ``{"day", "slot"}``: today's
    sessions that will be ticked, and the later ones that will be deleted.
    """
    to_tick, to_free = done_effects(matter, today)
    if not to_tick and not to_free:
        return None
    return {
        "tick": [{"day": day_label(booking.slot_date), "slot": booking.slot} for booking in to_tick],
        "free": [{"day": day_label(booking.slot_date), "slot": booking.slot} for booking in to_free],
    }


def reopen(matter):
    """Open the matter again.

    Its sessions stay as they are: a session done is still a session done, and
    today's can be opened again on its own (Mark done > today's session). The
    later sessions ``mark_done`` let go stay gone - plan them again.
    """
    matter.done_at = None
    matter.is_archived = False


def done_message(matter, ticked, freed):
    """What marking a matter done says: it is done, and what became of its sessions."""
    parts = [f"{matter.title} is done."]
    if ticked:
        parts.append("Today's session is ticked off.")
    if freed:
        parts.append(f"{freed} later session{'s' if freed != 1 else ''} let go.")
    return " ".join(parts)


def _set_aside(matters, states, today):
    """The postponed chain heads and what waits behind them, for the Postponed list.

    Returns ``(entries, ids)``: one entry per head, soonest back first, and the
    ids of every matter set aside (the heads and their waiting matters).
    """
    open_ids = {matter.id for matter in matters}
    waiting_on = {}
    for matter in matters:
        if matter.waiting_for_project_id in open_ids:
            waiting_on.setdefault(matter.waiting_for_project_id, []).append(matter)
    for siblings in waiting_on.values():
        siblings.sort(key=lambda other: other.title.lower())

    heads = sorted(
        (
            matter
            for matter in matters
            if states[matter.id]["is_postponed"] and matter.waiting_for_project_id not in open_ids
        ),
        key=lambda matter: (matter.postponed_until, matter.title.lower()),
    )
    entries, ids = [], set()
    for head in heads:
        ids.add(head.id)
        waiting = []

        def walk(matter, depth):
            for child in waiting_on.get(matter.id, []):
                if child.id in ids:
                    continue
                ids.add(child.id)
                state = states[child.id]
                waiting.append(
                    {
                        "matter": child,
                        "state": state,
                        "depth": depth,
                        "waits_for": matter.title,
                        # The row it hangs under names what it waits for. Its own
                        # postponement says more when it outlasts the head's.
                        "reason": state["reason"] if state["is_postponed"] else "waits for it",
                        "url": url_for("matters.matter_detail", matter_id=child.id),
                    }
                )
                walk(child, depth + 1)

        walk(head, 1)
        entries.append(
            {
                "matter": head,
                "state": states[head.id],
                "until": day_label(head.postponed_until),
                "days": (head.postponed_until - today).days,
                "url": url_for("matters.matter_detail", matter_id=head.id),
                "waiting": waiting,
            }
        )
    return entries, ids


def diagram(user_id, today=None):
    """Every open matter, laid out as the Projects page lays out waiting.

    The open matters, plus the done ones an open one still waits behind (drawn
    faded, so a chain reads from its start). A matter waiting for nothing is a
    root on the left - a matter on its own is a root with no children, one row
    - and each column to the right is one more step of waiting. Chains come
    first, then the matters on their own, those needing attention first.

    A matter postponed to a later day that heads its chain - it waits for no
    open matter - is set aside rather than drawn, together with every open
    matter waiting behind it: nothing in that chain can move before it comes
    back. Each is listed under ``postponed`` by the day it comes back, its
    waiting matters under it (``waiting``, in chain order, with their depth).
    A postponed matter further down a chain whose head is not postponed stays
    in the diagram, since taking it out would break the chain.
    Returns None when there are no open matters.
    """
    today = today or today_local()
    matters = open_matters(user_id)
    if not matters:
        return None
    states = states_for(matters, today)
    postponed, aside_ids = _set_aside(matters, states, today)
    everything_open = [matter for matter in matters if matter.id not in aside_ids]

    by_id = {matter.id: matter for matter in everything_open}
    for matter in list(everything_open):
        current = matter.waiting_for
        while current is not None and current.is_matter and current.id not in by_id:
            by_id[current.id] = current
            current = current.waiting_for
    everything = list(by_id.values())
    states = {**states, **states_for([matter for matter in everything if matter.id not in states], today)}

    children = {}
    for matter in everything:
        if matter.waiting_for_project_id in by_id:
            children.setdefault(matter.waiting_for_project_id, []).append(matter)
    for siblings in children.values():
        siblings.sort(key=lambda other: other.title.lower())

    nodes, placed = [], {}
    cursor = 0

    def place(matter, depth):
        nonlocal cursor
        state = states[matter.id]
        node = {
            "id": matter.id,
            "title": matter.title,
            "url": url_for("matters.matter_detail", matter_id=matter.id),
            "status": state["status"],
            # The arrows already say what it waits for: the card only says so.
            "reason": "waiting"
            if state["waiting_for"] is not None and state["status"] == STATUS_OK
            else state["reason"].replace(" sessions planned", " planned").replace(" session planned", " planned"),
            "state": state,
            "deadline": day_label(matter.session_deadline) if matter.session_deadline else "",
            "x": depth * (NODE_WIDTH + COLUMN_GAP),
        }
        placed[matter.id] = node
        nodes.append(node)
        kids = [child for child in children.get(matter.id, []) if child.id not in placed]
        if kids:
            centres = [place(child, depth + 1) for child in kids]
            centre = (centres[0] + centres[-1]) / 2
        else:
            centre = cursor + NODE_HEIGHT / 2
            cursor += NODE_HEIGHT + ROW_GAP
        node["y"] = round(centre - NODE_HEIGHT / 2)
        return centre

    roots = [matter for matter in everything if matter.waiting_for_project_id not in by_id]
    roots.sort(
        key=lambda matter: (
            matter.id not in children,
            states[matter.id]["status"] != STATUS_ATTENTION,
            matter.title.lower(),
        )
    )
    previous_was_chain = None
    for matter in roots + everything:
        if matter.id in placed:
            continue
        is_chain = matter.id in children
        # A little air between chains, and once between the chains and the rest.
        if previous_was_chain is not None and (is_chain or previous_was_chain):
            cursor += TREE_GAP - ROW_GAP
        place(matter, 0)
        previous_was_chain = is_chain

    edges = []
    for matter in everything:
        parent = placed.get(matter.waiting_for_project_id)
        if parent is None:
            continue
        child = placed[matter.id]
        x1 = parent["x"] + NODE_WIDTH
        y1 = parent["y"] + NODE_HEIGHT / 2
        x2 = child["x"]
        y2 = child["y"] + NODE_HEIGHT / 2
        bend = COLUMN_GAP / 2
        edges.append(
            {
                "path": f"M{x1} {y1:g} C{x1 + bend:g} {y1:g} {x2 - bend:g} {y2:g} {x2 - 2} {y2:g}",
                "is_done": parent["status"] == STATUS_DONE,
            }
        )

    return {
        "nodes": nodes,
        "edges": edges,
        "node_width": NODE_WIDTH,
        "node_height": NODE_HEIGHT,
        "width": max((node["x"] for node in nodes), default=0) + NODE_WIDTH,
        "height": max((node["y"] for node in nodes), default=0) + NODE_HEIGHT,
        # Coming back within a week, then later: the two groups the list draws.
        "postponed_soon": [entry for entry in postponed if entry["days"] <= 7],
        "postponed_later": [entry for entry in postponed if entry["days"] > 7],
        "postponed_count": len(postponed),
        "postponed_waiting_count": sum(len(entry["waiting"]) for entry in postponed),
        "drawn_count": len(everything_open),
        "open_count": len(matters),
        "attention_count": sum(1 for matter in matters if states[matter.id]["status"] == STATUS_ATTENTION),
    }
