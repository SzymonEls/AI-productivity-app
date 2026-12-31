from datetime import date, timedelta

from flask import Blueprint, current_app, jsonify, redirect, render_template, request, send_from_directory, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import SQLAlchemyError

from ..extensions import db
from ..integrations.feeds import events_by_date, has_stale_feeds
from ..projects.day_notes import notes_from
from ..projects.slots import (
    prime_session_window,
    SLOTS,
    TIMED_SLOTS,
    health_history,
    slots_for_date,
    system_health,
    today_local,
    unscheduled_mini_projects,
    unscheduled_projects,
)
from ..inbox.routes import filing_projects, items_for
from ..matters.service import matters_needing_attention
from ..mood.routes import mood_history, mood_summary
from ..tasks.routes import overdue_tasks, tasks_from
from ..time_tracking.service import daily_totals_by_project, project_last_session_labels


main_bp = Blueprint("main", __name__)


@main_bp.route("/")
def home():
    """Today's A/B/C slots, plus the projects with no next session planned.

    The lines under the three cards are today's sheet on the schedule board, on
    the page you actually start the day on: the events off the subscribed
    calendars and the notes written by hand. Both come from the same two calls
    the board makes, asked for one day instead of a month.

    There is nothing to show a signed-out visitor, so send them to the login
    page rather than a page of empty placeholders.
    """
    if not current_user.is_authenticated:
        return redirect(url_for("auth.login"))

    from ..projects.routes import serialize_slot_card

    today = today_local()
    booked = slots_for_date(current_user.id, today)
    # One query for every project's time today, rather than one per slot.
    totals = daily_totals_by_project(current_user.id, today)
    unplanned = unscheduled_projects(current_user.id)
    # Today's three cards are weighed against the sessions before them: one
    # day's window, two small queries (see prime_session_window).
    prime_session_window(current_user.id, today, today, today)
    slot_cards = [serialize_slot_card(slot, booked[slot], totals, today) for slot in SLOTS]
    # Two more queries on a page that already makes several. The projects are
    # fetched even with an empty inbox: the + on its widget can fill it without
    # a reload, and the picker it would then need has to already be on the page.
    inbox_items = items_for(current_user.id)
    inbox_projects = filing_projects(current_user.id)
    # Shaped like one of the schedule's days, because it is rendered by the same
    # macro. Only the three keys that macro reads are here: the slots above it
    # are today's cards, which the page already has.
    day_lines = {
        "date": today,
        "notes": notes_from(current_user.id, today, today).get(today, []),
        # Off the cached copy of each calendar, with no network in the render -
        # see the note above [data-calendar-refresh] in the template.
        "events": events_by_date(current_user.id, today, today).get(today, []),
    }

    # Today's tasks, with whatever was left open on a day already gone above
    # them: this is the one page that would otherwise never show those again.
    todays_tasks = tasks_from(current_user.id, today, today).get(today, [])
    # A task put in one of today's blocks is that block's card instead of a
    # line in the list, the way the schedule draws it.
    for card in slot_cards:
        if card["project"] is None:
            card["task"] = next((task for task in todays_tasks if task.slot == card["slot"]), None)
    in_cards = {id(card["task"]) for card in slot_cards if card["task"] is not None}
    task_lines = overdue_tasks(current_user.id, today) + [
        task for task in todays_tasks if id(task) not in in_cards
    ]

    return render_template(
        "home.html",
        today=today,
        task_lines=task_lines,
        day_lines=day_lines,
        calendar_window=(today, today),
        # Nothing to ask for when every calendar is fresh, or there are none.
        refresh_calendars=has_stale_feeds(current_user),
        slot_cards=slot_cards,
        timed_slots=TIMED_SLOTS,
        unplanned_projects=unplanned,
        # New plan mode: mini-projects with fewer sessions planned than needed.
        unplanned_mini_projects=unscheduled_mini_projects(current_user.id),
        project_last_session_labels=project_last_session_labels(current_user.id, unplanned),
        health=system_health(current_user.id),
        mood=mood_summary(current_user.id),
        inbox_items=inbox_items,
        inbox_projects=inbox_projects,
        # The matters that are not OK, for the widget before Calendar & notes.
        matters_attention=matters_needing_attention(current_user.id, today),
        tomorrow=today + timedelta(days=1),
    )


@main_bp.route("/settings/not-scheduled", methods=["POST"])
@login_required
def save_not_scheduled_setting():
    """Show or hide the home page's Not scheduled widget: JSON ``{"hidden": bool}``."""
    data = request.get_json(silent=True)
    hidden = data.get("hidden") if isinstance(data, dict) else None
    if not isinstance(hidden, bool):
        return jsonify({"ok": False, "message": "hidden must be true or false."}), 400
    current_user.is_not_scheduled_hidden = hidden
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return jsonify({"ok": False, "message": "Failed to save the setting."}), 500
    return jsonify({"ok": True, "message": f"Not scheduled is {'hidden from' if hidden else 'shown on'} the home page."})


@main_bp.route("/health/history")
@login_required
def health_history_data():
    """The health chart's points, fetched when the widget's Show is pressed.

    Not part of home(): it reads three weeks of bookings to work out fifteen
    overlapping weeks, and the home page is opened far more often than the
    chart is wanted.

    Each point also carries the week's mood average as it stood that day, for
    the chart's second line; ``mood`` is None where no day in that week was
    rated, and the line breaks there.
    """
    history = health_history(current_user.id)
    moods = mood_history(
        current_user.id, [date.fromisoformat(point["date"]) for point in history]
    )
    for point in history:
        mood = moods[date.fromisoformat(point["date"])]
        point["mood"] = mood["average"]
        point["mood_days"] = mood["rated_days"]
        point["mood_score"] = mood["score"]
    return jsonify({"ok": True, "history": history})


@main_bp.route("/manifest.webmanifest")
def web_manifest():
    """Serve the PWA manifest from the app root."""

    return send_from_directory(
        current_app.static_folder,
        "manifest.webmanifest",
        mimetype="application/manifest+json",
    )


@main_bp.route("/service-worker.js")
def service_worker():
    """Serve a root-scoped, online-only service worker."""

    response = send_from_directory(
        current_app.static_folder,
        "service-worker.js",
        mimetype="application/javascript",
    )
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Service-Worker-Allowed"] = "/"
    return response
