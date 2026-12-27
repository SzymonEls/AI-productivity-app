"""
Read-only public demo mode, switched on with DEMO_MODE in the environment.

Everything here is wired up once, while `create_app()` runs. When DEMO_MODE is
off, `register_demo_mode` returns immediately after setting a single Jinja
global, so a normal installation registers no request hook and no context
processor - request handling is byte-for-byte what it was
before this module existed.
"""

import random
from datetime import datetime, timedelta, timezone

import click
from flask import flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import SQLAlchemyError

from .extensions import db
from .models import (
    DayNote,
    Project,
    ProjectDaySlot,
    ProjectTimeEntry,
    User,
)


# Requests that may still write while the demo is read-only. The login POST has
# to go through, and so does the daily refresh, which does nothing unless the
# sample data is from another day; logout is a GET and never reaches the guard.
DEMO_ALLOWED_ENDPOINTS = frozenset({"auth.login", "demo_refresh"})
DEMO_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# What a signed-in visitor can still load while the sample data is out of date.
DEMO_REFRESH_EXEMPT_ENDPOINTS = frozenset(
    {"demo_refresh", "auth.logout", "main.service_worker", "main.web_manifest", "static"}
)

# The demo shows matters only. Projects, tasks and the inbox are what matters
# are replacing (ARCHITECTURE.md, point 32), so in demo mode the templates leave
# them out, and the tags with them, and these pages, still reachable by address, lead to the Matters tab.
DEMO_HIDDEN_ENDPOINTS = frozenset(
    {
        "inbox.capture_page",
        "projects.archived_projects",
        "projects.create_project",
        "projects.dashboard",
        "projects.tags_page",
        "projects.timeline_view",
        "tasks.tasks_page",
    }
)


def register_demo_mode(app):
    """Install demo mode, or get out of the way entirely when it is off."""

    if not app.config.get("DEMO_MODE"):
        app.jinja_env.globals["demo_mode"] = False
        return

    app.jinja_env.globals["demo_mode"] = True
    app.jinja_env.globals["demo_banner_message"] = app.config.get("DEMO_BANNER_MESSAGE", "")
    _register_write_guard(app)
    _register_daily_refresh(app)
    _register_hidden_pages(app)
    _register_seed_command(app)


def _register_write_guard(app):
    """Reject every state-changing request with the app's usual error shape."""

    from . import wants_json_response

    message = app.config.get("DEMO_BLOCK_MESSAGE", "Demo mode - changes are disabled.")

    @app.before_request
    def block_demo_writes():
        if request.method not in DEMO_WRITE_METHODS:
            return None
        if request.endpoint in DEMO_ALLOWED_ENDPOINTS:
            return None

        if wants_json_response():
            return jsonify({"ok": False, "message": message}), 403

        flash(message, "warning")
        return redirect(request.referrer or url_for("main.home"))


def _register_hidden_pages(app):
    """Send the pages the demo leaves out to the Matters tab."""

    @app.before_request
    def skip_hidden_pages():
        if request.method == "GET" and request.endpoint in DEMO_HIDDEN_ENDPOINTS:
            return redirect(url_for("matters.index"))
        return None


def _register_daily_refresh(app):
    """Rebuild the sample data on the first visit of each day.

    Everything in it is dated relative to the day it was seeded, so yesterday's
    copy opens on empty blocks. The first page asked for after signing in leads
    to a waiting page, which posts back here, and then opens the page asked for.
    """

    @app.before_request
    def refresh_stale_demo():
        from . import wants_json_response

        if request.method != "GET" or request.endpoint in DEMO_REFRESH_EXEMPT_ENDPOINTS:
            return None
        if request.endpoint is None or wants_json_response():
            return None
        if not current_user.is_authenticated or not _is_stale_demo_account(app, current_user):
            return None
        if session.get("demo_refresh_failed") == _today():
            return None
        return redirect(url_for("demo_refresh", next=request.full_path.rstrip("?")))

    @app.route("/demo/refresh", methods=["GET", "POST"])
    @login_required
    def demo_refresh():
        from . import wants_json_response

        next_url = _local_path(request.args.get("next"))
        if request.method == "GET":
            if not _is_stale_demo_account(app, current_user):
                return redirect(next_url)
            return render_template("demo_refresh.html", next_url=next_url)

        try:
            if _is_stale_demo_account(app, current_user):
                _refresh_demo_account(app, current_user._get_current_object())
        except SQLAlchemyError:
            db.session.rollback()
            app.logger.exception("Refreshing the demo data failed")
            # Old sample data beats a demo nobody can get into: this visitor
            # is let through for today, and the next one tries again.
            session["demo_refresh_failed"] = _today()
            if wants_json_response():
                return jsonify({"ok": False, "message": "The demo data could not be refreshed."}), 500
        else:
            if wants_json_response():
                return jsonify({"ok": True})
        return redirect(next_url)


def _today():
    from .projects.slots import today_local

    return today_local().isoformat()


def _local_path(target):
    """``target`` if it is a path on this site, otherwise the home page."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        if target.isprintable():
            return target
    return url_for("main.home")


def _is_stale_demo_account(app, user):
    """Whether ``user`` is the demo account and was seeded on another day.

    Seeding creates the account, so its ``created_at`` is the date of the data.
    """
    from .time_tracking.service import app_timezone, ensure_utc

    email = app.config.get("DEFAULT_LOGIN_EMAIL", "").strip().lower()
    if not email or not app.config.get("DEFAULT_LOGIN_PASSWORD") or user.email != email:
        return False
    return ensure_utc(user.created_at).astimezone(app_timezone()).date().isoformat() != _today()


def _refresh_demo_account(app, user):
    """Seed the demo again, once, however many visitors ask at the same time."""
    # The update takes the write lock, and only the first request finds the old
    # date still there; the others wait for it to commit and match no row.
    claimed = User.query.filter_by(id=user.id, created_at=user.created_at).update(
        {"created_at": datetime.now(timezone.utc)}, synchronize_session=False
    )
    if claimed:
        _build_demo_account(user.email, app.config["DEFAULT_LOGIN_PASSWORD"], user)
    db.session.commit()


def _register_seed_command(app):
    @app.cli.command("seed-demo")
    @click.option("--reset", is_flag=True, help="Delete the demo account first and seed it again.")
    def seed_demo_command(reset):
        """Fill the demo database with sample content."""
        seed_demo_data(app, reset=reset)


def seed_demo_data(app, reset=False):
    """
    Create the demo account and enough content for every screen to show
    something. Idempotent: an existing demo account is left alone unless
    ``reset`` is passed.
    """
    email = app.config.get("DEFAULT_LOGIN_EMAIL", "").strip().lower()
    password = app.config.get("DEFAULT_LOGIN_PASSWORD", "")
    if not email or not password:
        click.echo("Set DEFAULT_LOGIN_EMAIL and DEFAULT_LOGIN_PASSWORD before seeding.")
        return

    existing = User.query.filter_by(email=email).first()
    if existing and not reset:
        click.echo(f"Demo account {email} already exists; nothing to do.")
        return

    try:
        matters = _build_demo_account(email, password, existing)
        db.session.commit()
    except SQLAlchemyError as error:
        db.session.rollback()
        click.echo(f"Seeding failed: {error}")
        return

    click.echo(f"Seeded demo account {email} with {len(matters)} matters.")


def _build_demo_account(email, password, existing=None):
    """Create the account with its content, in place of ``existing``. No commit."""
    user = User(username="demo", email=email)
    if existing and existing.check_password(password):
        # The same id, password and session token keep visitors who are already
        # signed in signed in.
        user.id = existing.id
        user.password_hash = existing.password_hash
        user.session_token = existing.session_token
    else:
        user.set_password(password)

    if existing:
        # Matters, time entries and the daily plan all cascade
        # off User, so deleting the account clears the whole demo.
        db.session.delete(existing)
        db.session.flush()

    db.session.add(user)
    db.session.flush()

    matters = _seed_matters(user)
    _seed_day_slots(user, matters)
    _seed_day_notes(user)
    _seed_time_entries(user, matters)
    return matters


def _seed_matters(user):
    """Create sample matters, one for every state the Matters tab can show.

    Two need attention, short of planned sessions, two are OK because theirs are
    planned, one is OK because it waits for another, one is
    postponed for the third time and so wears the "Close?" badge, and one is
    done. Their sessions are booked in ``_seed_day_slots``. Returned by title.
    """
    from .projects.slots import today_local
    from .time_tracking.service import utc_now

    today = today_local()
    definitions = [
        {
            "title": "Physics lab report",
            "done_when": "The report is uploaded and the tutor has confirmed it.",
            "sessions_needed": 3,
            "session_deadline": today + timedelta(days=6),
            "plan": (
                "# Measurements\n"
                "- [x] Collect the readings\n"
                "- [x] Estimate the errors\n"
                "\n"
                "# Report\n"
                "- [ ] Plot the results\n"
                "- [ ] Write the conclusions\n"
                "- [ ] Check it against the template\n"
            ),
        },
        {
            "title": "Lab presentation",
            "sessions_needed": 2,
            "session_deadline": today + timedelta(days=12),
            "waiting_for": "Physics lab report",
            "plan": "- [ ] Pick the three charts worth showing\n- [ ] Rehearse once out loud\n",
        },
        {
            "title": "Algebra problem set 5",
            "sessions_needed": 2,
            "session_deadline": today + timedelta(days=4),
            "plan": "- [ ] Problems 1-4\n- [ ] Problems 5-8\n",
        },
        {
            "title": "Scholarship application",
            "done_when": "The confirmation e-mail has arrived.",
            "sessions_needed": 2,
            "session_deadline": today + timedelta(days=9),
            "plan": (
                "- [x] Read the rules\n"
                "- [ ] Write the statement\n"
                "- [ ] Collect the certificates\n"
                "- [ ] Send it\n"
            ),
        },
        {
            "title": "Plan the ski trip",
            "done_when": "The room is booked and everyone knows the dates.",
            "plan": "- [x] Agree on the dates\n- [ ] Compare three places to stay\n- [ ] Book the room\n",
        },
        {
            "title": "Renew the passport",
            "postponed_until": today + timedelta(days=20),
            "postpone_count": 3,
            "plan": "- [ ] New photo\n- [ ] Book an appointment at the office\n",
        },
        {
            "title": "Set up the new laptop",
            "is_done": True,
            "plan": "- [x] Move the files\n- [x] Turn on backups\n",
        },
    ]

    matters = {}
    for definition in definitions:
        is_done = definition.get("is_done", False)
        matter = Project(
            owner=user,
            title=definition["title"],
            short_goal=definition.get("done_when", ""),
            long_goal=definition["plan"],
            is_matter=True,
            sessions_needed=definition.get("sessions_needed", 1),
            session_deadline=definition.get("session_deadline"),
            postponed_until=definition.get("postponed_until"),
            postpone_count=definition.get("postpone_count", 0),
            # Marking a matter done archives it (mark_done in matters/service.py).
            is_archived=is_done,
            done_at=utc_now() if is_done else None,
        )
        db.session.add(matter)
        matters[matter.title] = matter

    for definition in definitions:
        if "waiting_for" in definition:
            matters[definition["title"]].waiting_for = matters[definition["waiting_for"]]

    db.session.flush()
    return matters


def _seed_day_slots(user, matters):
    """
    Book today's A/B/C, two later sessions and two already done.

    Leaves the lab report and the problem set one session short each, so both
    need attention.
    """
    from .projects.slots import today_local

    today = today_local()
    bookings = [
        (today - timedelta(days=5), "B", matters["Set up the new laptop"]),
        (today - timedelta(days=1), "B", matters["Physics lab report"]),
        (today, "A", matters["Algebra problem set 5"]),
        (today, "B", matters["Physics lab report"]),
        (today, "C", matters["Scholarship application"]),
        (today + timedelta(days=3), "A", matters["Plan the ski trip"]),
        (today + timedelta(days=4), "A", matters["Scholarship application"]),
    ]

    for day, slot, matter in bookings:
        db.session.add(
            ProjectDaySlot(
                owner=user,
                project=matter,
                slot_date=day,
                slot=slot,
                # The days gone by are done, and one of today's sessions too, so the
                # demo shows a finished block next to the ones still to do.
                is_done=(day < today or (day == today and slot == "A")),
            )
        )

    db.session.flush()


def _seed_day_notes(user):
    """Write a couple of notes under the blocks, today and on a day gone by.

    One of each, because the two read differently: a note on today is something
    still to do beside the work, and the one in the archive is what the day
    turned out to be like - which is the half of the feature a visitor would
    otherwise have to go looking for.
    """
    from .projects.slots import today_local

    today = today_local()
    notes = [
        (today, "Call the bike shop before 5"),
        (today, "Ask about the deadline for the grant form"),
        (today + timedelta(days=2), "Bring the notes from last week"),
        (today - timedelta(days=1), "Short session — slept badly"),
    ]

    for day, body in notes:
        db.session.add(DayNote(owner=user, note_date=day, body=body))

    db.session.flush()


def _seed_time_entries(user, matters):
    """
    Spread finished work sessions over the last two weeks so the time-tracking
    charts have something to draw.

    Dates are relative to now, so the demo never looks stale. No entry is left
    running: an open timer would look frozen when pause is blocked.
    """
    trackable = [
        matters[title]
        for title in (
            "Physics lab report",
            "Algebra problem set 5",
            "Scholarship application",
            "Plan the ski trip",
        )
    ]

    descriptions = [
        "First draft",
        "Reading and notes",
        "Working through the problems",
        "Checking the numbers",
        "Comparing options",
        "Planning the next step",
    ]

    generator = random.Random(20260801)
    now = datetime.now(timezone.utc)

    for days_ago in range(14):
        day = now - timedelta(days=days_ago)
        for project in generator.sample(trackable, generator.randint(1, min(2, len(trackable)))):
            start_hour = generator.randint(9, 17)
            started_at = day.replace(
                hour=start_hour,
                minute=generator.choice((0, 15, 30, 45)),
                second=0,
                microsecond=0,
            )
            duration = timedelta(minutes=generator.choice((25, 40, 55, 70, 95)))
            if started_at + duration > now:
                continue

            db.session.add(
                ProjectTimeEntry(
                    owner=user,
                    project=project,
                    project_title_snapshot=project.title,
                    started_at=started_at,
                    ended_at=started_at + duration,
                    description=generator.choice(descriptions),
                )
            )

    db.session.flush()
