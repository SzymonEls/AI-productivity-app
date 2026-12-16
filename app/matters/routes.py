from datetime import timedelta

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import SQLAlchemyError

from ..extensions import db
from ..models import Project, ProjectDaySlot
from ..projects.mini_projects import parse_deadline
from ..projects.slots import set_session_done, today_local, upcoming_bookings
from ..time_tracking.service import active_entry_for_user, app_timezone, ensure_utc, entry_elapsed_seconds, utc_now
from .service import (
    SESSIONS_NEEDED_MAX,
    TITLE_MAX_LENGTH,
    chain,
    day_label,
    diagram,
    done_matters,
    duration_label,
    done_message,
    last_session_offer,
    done_warning,
    mark_done,
    postpone as postpone_matter,
    matter_state,
    matters_needing_attention,
    reopen,
    states_for,
    tracked_time,
    waiting_choices,
    waiting_links,
    waits_on,
)

matters_bp = Blueprint("matters", __name__, url_prefix="/matters")

MATTER_VIEWS = ("chains", "attention", "done")
# Where a form posted from more than one page goes back to.
RETURN_TO = {"home": "main.home", "matters": "matters.index"}


def _get_user_matter_or_404(matter_id):
    return Project.query.filter_by(id=matter_id, user_id=current_user.id, is_matter=True).first_or_404()


def _back(matter):
    target = RETURN_TO.get(request.form.get("next", ""))
    if target:
        return redirect(url_for(target))
    return redirect(url_for("matters.matter_detail", matter_id=matter.id))


def _commit(failure):
    try:
        db.session.commit()
        return True
    except SQLAlchemyError:
        db.session.rollback()
        flash(failure, "danger")
        return False


def _wants_json():
    return request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest"


def _state_payload(matter):
    state = matter_state(matter)
    return {
        "status": state["status"],
        "status_label": state["status_label"],
        "reason": state["reason"],
        "sessions_done": state["sessions_done"],
        "sessions_planned": state["sessions_planned"],
        "sessions_needed": state["sessions_needed"],
    }


@matters_bp.route("/")
@login_required
def index():
    """The Matters tab: the chains as a diagram, the ones needing attention, the done ones."""
    view = request.args.get("view", "chains")
    if view not in MATTER_VIEWS:
        view = "chains"
    today = today_local()
    attention = matters_needing_attention(current_user.id, today)
    context = {
        "view": view,
        "attention": attention,
        "today": today,
        "tomorrow": today + timedelta(days=1),
        "next_page": "matters",
    }
    if view == "chains":
        context["diagram"] = diagram(current_user.id, today)
    elif view == "done":
        matters = done_matters(current_user.id)
        context["done"] = matters
        context["states"] = states_for(matters, today)
    return render_template("matters/index.html", **context)


@matters_bp.route("/create", methods=["POST"])
@login_required
def create_matter():
    title = request.form.get("title", "").strip()
    if not title:
        flash("A matter needs a name.", "danger")
        return redirect(url_for("matters.index"))
    if len(title) > TITLE_MAX_LENGTH:
        flash(f"A matter's name is at most {TITLE_MAX_LENGTH} characters.", "danger")
        return redirect(url_for("matters.index"))
    matter = Project(
        owner=current_user,
        title=title,
        short_goal="",
        long_goal="",
        is_matter=True,
        sessions_needed=1,
    )
    db.session.add(matter)
    if not _commit("Failed to create the matter. The database is unavailable for writing."):
        return redirect(url_for("matters.index"))
    return redirect(url_for("matters.matter_detail", matter_id=matter.id))


@matters_bp.route("/<int:matter_id>")
@login_required
def matter_detail(matter_id):
    matter = _get_user_matter_or_404(matter_id)
    today = today_local()
    before, after = chain(matter)
    states = states_for([matter, *before, *after], today)
    total_seconds, entries = tracked_time(matter)
    active = active_entry_for_user(current_user.id)
    timer_running = active is not None and active.project_id == matter.id
    sessions = upcoming_bookings(current_user.id, matter.id)
    today_session = ProjectDaySlot.query.filter_by(project_id=matter.id, slot_date=today).first()
    return render_template(
        "matters/matter_detail.html",
        matter=matter,
        today_session=today_session,
        # Ticking today's session, when it is the last one planned, asks what next first.
        session_offer=last_session_offer(today_session, today) if today_session and not today_session.is_done else None,
        done_warning=done_warning(matter, today) if matter.done_at is None else None,
        state=states[matter.id],
        before=before,
        after=after,
        states=states,
        today=today,
        tomorrow=today + timedelta(days=1),
        upcoming_sessions=sessions,
        done_sessions=sorted(
            (booking for booking in matter.day_slots if booking.is_done),
            key=lambda booking: booking.slot_date,
            reverse=True,
        )[:5],
        waiting_choices=waiting_choices(matter),
        tracked_label=duration_label(total_seconds),
        time_entries=[
            {"day": day_label(ensure_utc(entry.started_at).astimezone(app_timezone()).date()), "label": duration_label(entry_elapsed_seconds(entry))}
            for entry in entries
        ],
        entry_count=len(matter.time_entries),
        timer_running=timer_running,
        timer_seconds=entry_elapsed_seconds(active) if timer_running else 0,
        day_label=day_label,
        sessions_needed_max=SESSIONS_NEEDED_MAX,
    )


@matters_bp.route("/<int:matter_id>/edit", methods=["POST"])
@login_required
def edit_matter(matter_id):
    """Save what the page edits in place: title, plan, "done when", sessions needed.

    Only the fields sent change. Answers JSON, the plan's autosave being the
    main caller.
    """
    matter = _get_user_matter_or_404(matter_id)
    data = request.get_json(silent=True) if request.is_json else request.form
    data = data or {}

    if "title" in data:
        title = str(data.get("title") or "").strip()
        if not title:
            return jsonify({"ok": False, "message": "A matter needs a name."}), 400
        if len(title) > TITLE_MAX_LENGTH:
            return jsonify({"ok": False, "message": f"A matter's name is at most {TITLE_MAX_LENGTH} characters."}), 400
        matter.title = title
    if "plan" in data:
        matter.long_goal = str(data.get("plan") or "").rstrip()
    if "done_when" in data:
        matter.short_goal = str(data.get("done_when") or "").strip()
    if "sessions_needed" in data:
        try:
            needed = int(data.get("sessions_needed"))
        except (TypeError, ValueError):
            needed = 0
        if not 1 <= needed <= SESSIONS_NEEDED_MAX:
            return jsonify({"ok": False, "message": f"Sessions needed is 1 to {SESSIONS_NEEDED_MAX}."}), 400
        matter.sessions_needed = needed

    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return jsonify({"ok": False, "message": "Failed to save the matter."}), 500
    return jsonify({"ok": True, "matter": {"title": matter.title, **_state_payload(matter)}})


@matters_bp.route("/<int:matter_id>/deadline", methods=["POST"])
@login_required
def set_deadline(matter_id):
    """The matter's deadline, or none for an empty date.

    It is the project's deadline column, so the schedule marks its day; unlike
    a project's it is not cleared by a session done after it.
    """
    matter = _get_user_matter_or_404(matter_id)
    try:
        deadline = parse_deadline(request.form.get("date", ""))
    except ValueError:
        flash("Give the deadline as a date.", "danger")
        return _back(matter)
    matter.session_deadline = deadline
    matter.session_deadline_time = None
    matter.session_deadline_day_before = False
    if _commit("Failed to save the deadline."):
        flash(f"Deadline set to {day_label(deadline)}." if deadline else "Deadline removed.", "success")
    return _back(matter)


@matters_bp.route("/<int:matter_id>/postpone", methods=["POST"])
@login_required
def postpone(matter_id):
    """Put the matter off: ``days`` from today, a date ``until``, or ``clear``."""
    matter = _get_user_matter_or_404(matter_id)
    today = today_local()
    if request.form.get("clear"):
        postpone_matter(matter, None, today)
        if _commit("Failed to save the postponement."):
            flash(f"{matter.title} is no longer postponed.", "success")
        return _back(matter)

    until = None
    if request.form.get("days"):
        try:
            until = today + timedelta(days=int(request.form["days"]))
        except ValueError:
            until = None
    else:
        try:
            until = parse_deadline(request.form.get("until", ""))
        except ValueError:
            until = None
    if until is None or until <= today:
        flash("Postpone it to a day after today.", "danger")
        return _back(matter)
    postpone_matter(matter, until, today)
    if _commit("Failed to save the postponement."):
        flash(f"{matter.title} is postponed until {day_label(until)}.", "success")
    return _back(matter)


@matters_bp.route("/<int:matter_id>/waiting-for", methods=["POST"])
@login_required
def set_waiting_for(matter_id):
    """Wait for another open matter, or (empty) for none. Never round in a circle."""
    matter = _get_user_matter_or_404(matter_id)
    raw = request.form.get("matter_id", "").strip()
    if not raw:
        matter.waiting_for_project_id = None
        matter.waiting_for_note = ""
        if _commit("Failed to save what the matter waits for."):
            flash(f"{matter.title} no longer waits for anything.", "success")
        return _back(matter)
    try:
        target_id = int(raw)
    except ValueError:
        target_id = None
    target = (
        Project.query.filter_by(id=target_id, user_id=current_user.id, is_matter=True).first()
        if target_id
        else None
    )
    if target is None or target.id == matter.id:
        flash("Pick another matter to wait for.", "danger")
        return _back(matter)
    if waits_on(matter.id, target.id, waiting_links(current_user.id)):
        flash(f"{target.title} already waits for {matter.title} - they cannot wait for each other.", "danger")
        return _back(matter)
    matter.waiting_for_project_id = target.id
    matter.waiting_for_note = ""
    if _commit("Failed to save what the matter waits for."):
        flash(f"{matter.title} now waits for {target.title}.", "success")
    return _back(matter)


@matters_bp.route("/<int:matter_id>/done", methods=["POST"])
@login_required
def mark_matter_done(matter_id):
    matter = _get_user_matter_or_404(matter_id)
    ticked, freed = mark_done(matter)
    if _wants_json():
        # The window after a last session ticked on the schedule archive asks this way.
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            return jsonify({"ok": False, "message": "Failed to mark the matter done."}), 500
        return jsonify({"ok": True, "message": done_message(matter, ticked, freed)})
    if _commit("Failed to mark the matter done."):
        flash(done_message(matter, ticked, freed), "success")
    return _back(matter)


@matters_bp.route("/<int:matter_id>/session-done", methods=["POST"])
@login_required
def matter_session_done(matter_id):
    """Tick today's session of the matter done, or open it again; the matter stays open."""
    matter = _get_user_matter_or_404(matter_id)
    done = request.form.get("done", "1") not in {"0", "false", "no", "off"}
    ok, message, _ = set_session_done(current_user.id, matter.id, today_local(), done)
    if not ok:
        flash("This matter has no session today.", "warning")
    elif _commit("Failed to update the session."):
        flash("Today's session is done." if done else "Today's session is open again.", "success")
        # "Plan more sessions" in the last-session window: the page opens the planner.
        if done and request.form.get("then") == "plan":
            return redirect(url_for("matters.matter_detail", matter_id=matter.id, plan=1))
    return _back(matter)


@matters_bp.route("/<int:matter_id>/reopen", methods=["POST"])
@login_required
def reopen_matter(matter_id):
    matter = _get_user_matter_or_404(matter_id)
    reopen(matter)
    if _commit("Failed to reopen the matter."):
        flash(f"{matter.title} is open again.", "success")
    return _back(matter)


@matters_bp.route("/<int:matter_id>/delete", methods=["POST"])
@login_required
def delete_matter(matter_id):
    """Delete a matter. Its timed entries stay, orphaned, as a project's do."""
    matter = _get_user_matter_or_404(matter_id)
    for entry in matter.time_entries:
        if entry.ended_at is None:
            entry.ended_at = utc_now()
        entry.project_title_snapshot = matter.title
    # SQLite does not enforce the key: the matters waiting for this one let go.
    for waiting in matter.waited_on_by:
        waiting.waiting_for_project_id = None
        waiting.waiting_for_note = ""
    db.session.delete(matter)
    if _commit("Failed to delete the matter."):
        flash("Matter deleted.", "info")
    return redirect(url_for("matters.index"))

