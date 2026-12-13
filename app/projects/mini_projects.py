"""
New plan mode: every "# " section of a project's plan but the last is a
mini-project with a deadline, a number of sessions it needs and the sessions
done so far. The last section stays a plain list (ideas, a backlog).

The plan itself stays Markdown in ``Project.long_goal``; a ``ProjectMiniProject``
row only carries what the text has no room for. Headings have no ids, so the
rows are tied to their sections by ``sync_mini_projects``: by title first, then
a section renamed in place keeps the row at its position. Anything else is a new
section, and a row whose section is gone is dropped.

Sessions stay the whole project's: they are booked, moved and warned about as
before. A session ticked done counts towards the first mini-project that still
needs one (``credit_session``) and remembers which, so reopening it takes that
one back. The count is only ever that: there is no setting it by hand.

Once the last session planned for a mini-project is ticked done and it had
all the sessions it needs planned, ticking it offers archiving the mini-project
(``archive_offer``): its section goes to the plan's archive, and a section
restored from there comes back at the top of the plan.

A session booked for the whole project, with no mini-project, is a *reserved*
session (``is_reserved``): a block kept for the project while it is still open
which mini-project gets it. The pages draw it with a dashed line, and planning a
mini-project offers the project's reserved sessions to be given to it
(``set_planned_mini_project`` in slots.py). It is not a new kind of booking:
only the absence of ``planned_mini_project_id`` in new plan mode.

Switching the mode off (``leave_new_plan_mode``) keeps the plan text and the
bookings, hands the nearest deadline still to come to the project, and drops the
rest of what the mini-projects knew.
"""

from datetime import datetime

from sqlalchemy import func

from ..extensions import db
from ..models import ProjectDaySlot, ProjectMiniProject
from ..time_tracking.service import app_timezone, ensure_utc, utc_now

MAX_SESSIONS = 99


def _today():
    return utc_now().astimezone(app_timezone()).date()


def plan_section_titles(markdown):
    """The plan's "# " headings that have text, in order - the server's sections.

    The same rule as the archive's section numbering
    (``_top_level_markdown_section_ranges`` in projects/routes.py).
    """
    titles = []
    for line in (markdown or "").splitlines():
        if line.startswith("# ") and line.strip()[2:].strip():
            titles.append(line.strip()[2:].strip())
    return titles


def mini_project_titles(markdown):
    """Every section but the last: those are the mini-projects."""
    return plan_section_titles(markdown)[:-1]


def sync_mini_projects(project):
    """Line the project's mini-project rows up with its plan's sections.

    Returns True when anything changed; the caller commits. Does nothing for a
    project outside new plan mode.
    """
    if not project.is_new_plan_mode:
        return False

    titles = [title[:300] for title in mini_project_titles(project.long_goal)]
    rows = sorted(project.mini_projects, key=lambda row: (row.position, row.id or 0))
    assigned = [None] * len(titles)
    used = set()

    # A section keeps its row wherever it moved, as long as its title stayed.
    for index, title in enumerate(titles):
        for row in rows:
            if id(row) not in used and row.title == title:
                assigned[index] = row
                used.add(id(row))
                break
    # A section renamed where it stands keeps the row at its place.
    for index in range(len(titles)):
        if assigned[index] is not None:
            continue
        for row in rows:
            if id(row) not in used and row.position == index:
                assigned[index] = row
                used.add(id(row))
                break

    changed = False
    for row in rows:
        if id(row) not in used:
            _drop(row)
            changed = True

    for index, title in enumerate(titles):
        row = assigned[index]
        if row is None:
            row = ProjectMiniProject(
                user_id=project.user_id,
                project=project,
                position=index,
                title=title,
                sessions_needed=1,
            )
            db.session.add(row)
            changed = True
        elif row.position != index or row.title != title:
            row.position = index
            row.title = title
            changed = True
    if changed:
        db.session.flush()
    return changed


def _drop(row):
    """Forget a mini-project whose section is gone; its sessions count towards none."""
    # Bookings first: their update flushes the session, which would otherwise
    # already delete the row as an orphan before the delete below.
    if row.id is not None:
        _release_bookings([row.id])
    if row in row.project.mini_projects:
        row.project.mini_projects.remove(row)
    if row.id is not None:
        db.session.delete(row)


def _release_bookings(ids):
    """Sessions planned for or counted towards these mini-projects go back to the project."""
    for column in (ProjectDaySlot.mini_project_id, ProjectDaySlot.planned_mini_project_id):
        ProjectDaySlot.query.filter(column.in_(ids)).update(
            {column.key: None}, synchronize_session="fetch"
        )


def credited_counts(project):
    """``{mini_project_id: done sessions credited to it}`` for the project."""
    rows = (
        db.session.query(ProjectDaySlot.mini_project_id, func.count(ProjectDaySlot.id))
        .filter(
            ProjectDaySlot.project_id == project.id,
            ProjectDaySlot.is_done.is_(True),
            ProjectDaySlot.mini_project_id.isnot(None),
        )
        .group_by(ProjectDaySlot.mini_project_id)
        .all()
    )
    return {mini_id: count for mini_id, count in rows}


def sessions_done(row, counts):
    return counts.get(row.id, 0)


def credit_session(booking):
    """Count a booking's session towards a mini-project, or take it back.

    Called wherever a session's done flag changes. Done and not yet counted:
    it goes to the mini-project it was planned for, or else to the first one that
    still needs a session (none when all have what they need). Not done: whatever it counted towards lets it go.
    """
    if not booking.is_done:
        booking.mini_project_id = None
        return
    project = booking.project
    if booking.mini_project_id is not None or project is None or not project.is_new_plan_mode:
        return
    # Planned for a mini-project: that is the one it counts towards, needed or not.
    if booking.planned_mini_project_id is not None:
        booking.mini_project_id = booking.planned_mini_project_id
        return
    sync_mini_projects(project)
    counts = credited_counts(project)
    for row in project.mini_projects:
        if sessions_done(row, counts) < row.sessions_needed:
            booking.mini_project_id = row.id
            return


def enter_new_plan_mode(project):
    project.is_new_plan_mode = True
    sync_mini_projects(project)


def leave_new_plan_mode(project):
    """Back to one plain plan: the nearest deadline goes to the project.

    The plan text and every booking stay. The project's own deadline is kept
    when it comes first; otherwise the nearest mini-project deadline from today
    on takes its place. Past deadlines have nothing left to say and are not
    carried over. The rest - the other deadlines, the session counts - goes.
    """
    today = _today()
    upcoming = sorted(row.deadline for row in project.mini_projects if row.deadline and row.deadline >= today)
    if upcoming and (project.session_deadline is None or upcoming[0] < project.session_deadline):
        project.session_deadline = upcoming[0]
        project.session_deadline_time = None
        project.session_deadline_day_before = False

    ids = [row.id for row in project.mini_projects if row.id is not None]
    if ids:
        _release_bookings(ids)
    for row in list(project.mini_projects):
        project.mini_projects.remove(row)
    project.is_new_plan_mode = False
    db.session.flush()


def deadline_label(day):
    return day.strftime("%d.%m")


def serialize_mini_projects(project, today=None):
    """What the plan's strips and get_project show, one entry per mini-project.

    Titles are plan text: a private project's caller hides them.
    """
    if not project.is_new_plan_mode:
        return []
    today = today or _today()
    counts = credited_counts(project)
    sessions = _sessions_by_mini_project(project)
    reserved = len(reserved_sessions(project, today))
    entries = []
    for row in project.mini_projects:
        entries_for_row = [_session_entry(booking, today) for booking in sessions.get(row.id, [])]
        done = sessions_done(row, counts)
        # Still to come: booked for it from today on, neither done nor failed.
        upcoming = sum(1 for entry in entries_for_row if entry["state"] == "planned")
        created = ensure_utc(row.created_at) if row.created_at else utc_now()
        created_day = created.astimezone(app_timezone()).date()
        entries.append(
            {
                "id": row.id,
                "position": row.position,
                "title": row.title,
                "deadline": row.deadline.isoformat() if row.deadline else None,
                "deadline_label": deadline_label(row.deadline) if row.deadline else "",
                "deadline_days": (row.deadline - today).days if row.deadline else None,
                "created_on": created_day.isoformat(),
                "age_days": max(0, (today - created_day).days),
                "sessions_needed": row.sessions_needed,
                "sessions_done": done,
                # Done plus still to come: what the strip's "done / planned /
                # needed" puts in the middle.
                "sessions_planned": done + upcoming,
                # Every session planned for it or counted towards it, earliest
                # first: the strip's chip names the next one, its calendar all.
                "sessions": entries_for_row,
                "planned_count": upcoming,
                # The project's reserved sessions from today on, which any of
                # its mini-projects can take: the same number on every strip.
                "reserved_count": reserved,
            }
        )
    return entries


def archive_offer(booking, today=None):
    """The mini-project to offer archiving once this session is ticked done, or None.

    Offered when the session ticked was the last one planned for its
    mini-project - nothing booked for it from today on is still open - and it
    had at least as many sessions planned as it needs: its sessions are all
    behind it. Titles are plan text: a private project's caller hides them.
    """
    if booking is None or not booking.is_done or booking.mini_project_id is None:
        return None
    project = booking.project
    if project is None or not project.is_new_plan_mode:
        return None
    entry = next(
        (row for row in serialize_mini_projects(project, today) if row["id"] == booking.mini_project_id),
        None,
    )
    if entry is None or entry["planned_count"] > 0 or entry["sessions_planned"] < entry["sessions_needed"]:
        return None
    return {
        "project_id": project.id,
        "project_title": project.title,
        "is_private": bool(project.is_private),
        "mini_project_id": entry["id"],
        "title": entry["title"],
        "sessions_done": entry["sessions_done"],
        "sessions_needed": entry["sessions_needed"],
    }


def _sessions_by_mini_project(project):
    found = {}
    bookings = (
        ProjectDaySlot.query.filter(
            ProjectDaySlot.project_id == project.id,
            (ProjectDaySlot.planned_mini_project_id.isnot(None)) | (ProjectDaySlot.mini_project_id.isnot(None)),
        )
        .order_by(ProjectDaySlot.slot_date.asc(), ProjectDaySlot.slot.asc())
        .all()
    )
    for booking in bookings:
        owner = booking.planned_mini_project_id or booking.mini_project_id
        found.setdefault(owner, []).append(booking)
    return found


def _session_entry(booking, today):
    if booking.is_done:
        state = "done"
    elif booking.is_failed:
        state = "failed"
    elif booking.slot_date < today:
        state = "missed"
    else:
        state = "planned"
    return {
        "date": booking.slot_date.isoformat(),
        "weekday": booking.slot_date.strftime("%a"),
        "slot": booking.slot,
        "state": state,
        "is_today": booking.slot_date == today,
        # Booked for the whole project and counted here once done.
        "is_planned_here": booking.planned_mini_project_id is not None,
    }


def matter_step(matter):
    """What a matter's block says under its title: "Matter", and its deadline if it has one."""
    if matter.session_deadline is None:
        return "Matter"
    day = matter.session_deadline
    return f"Matter · deadline {day.strftime('%a')} {day.day} {day.strftime('%b')}"


def is_reserved(booking):
    """A session of a project in new plan mode booked for no mini-project yet."""
    project = booking.project if booking is not None else None
    return bool(
        project is not None
        and project.is_new_plan_mode
        and not project.is_group
        and booking.planned_mini_project_id is None
    )


def reserved_sessions(project, today=None):
    """The project's reserved sessions still to come, earliest first.

    From today on and neither done nor failed: those are the ones a
    mini-project can still be given. Empty outside new plan mode.
    """
    if not project.is_new_plan_mode or project.is_group:
        return []
    today = today or _today()
    bookings = (
        ProjectDaySlot.query.filter(
            ProjectDaySlot.project_id == project.id,
            ProjectDaySlot.planned_mini_project_id.is_(None),
            ProjectDaySlot.slot_date >= today,
            ProjectDaySlot.is_done.is_(False),
            ProjectDaySlot.is_failed.is_(False),
        )
        .order_by(ProjectDaySlot.slot_date.asc(), ProjectDaySlot.slot.asc())
        .all()
    )
    return [_session_entry(booking, today) for booking in bookings]


RESERVED_STEP = "Reserved session"


def booking_step(booking):
    """What a booked block names as its step: the mini-project it was planned for, if any.

    None when the booking was made for the whole project - the caller then uses
    the plan's first heading (or a group's members), as before.
    """
    if booking is not None and booking.project is not None and booking.project.is_matter:
        return matter_step(booking.project)
    mini = booking.planned_mini_project if booking is not None else None
    if mini is None or booking.project is None or not booking.project.is_new_plan_mode:
        return None
    return mini.title


def mini_project_of(project, mini_project_id):
    """The project's mini-project with this id, or None."""
    if mini_project_id is None or not project.is_new_plan_mode:
        return None
    return next((row for row in project.mini_projects if row.id == mini_project_id), None)


def parse_deadline(value):
    """A deadline from a form or a tool: YYYY-MM-DD, or None for none."""
    value = (value or "").strip() if isinstance(value, str) else value
    if not value:
        return None
    day = datetime.strptime(value, "%Y-%m-%d").date()
    # A half-typed year ("0002") is a slip, never a deadline.
    if not 2000 <= day.year <= 2100:
        raise ValueError("A deadline's year has to be between 2000 and 2100.")
    return day
