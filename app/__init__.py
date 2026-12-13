import os
from datetime import datetime, timezone

from flask import Flask, jsonify, request, url_for
from flask_login import current_user
from flask_migrate import stamp as stamp_migrations, upgrade as apply_migrations
from sqlalchemy import inspect, text

from config import Config

from .extensions import db, login_manager, migrate
from .markdown_utils import render_markdown, render_project_markdown, strip_repeated_title


def create_app(config_class=Config):
    """Application factory used by Flask commands and local development."""

    app = Flask(
        __name__,
        instance_path=getattr(config_class, "INSTANCE_PATH", None),
        instance_relative_config=True,
    )
    app.config.from_object(config_class)

    os.makedirs(app.instance_path, exist_ok=True)

    db.init_app(app)
    login_manager.init_app(app)
    migrate.init_app(app, db)

    from .models import CalendarFeed, DayNote, InboxItem, LoginAttempt, MoodRating, Project, ProjectDaySlot, ProjectMiniProject, ProjectTimeEntry, ProjectTimelineGroup, ProjectTimelineItem, Task, User  # noqa: F401
    from .api.routes import api_bp
    from .auth.routes import auth_bp
    from .demo import register_demo_mode
    from .inbox.routes import inbox_bp
    from .integrations.routes import integrations_bp
    from .main.routes import main_bp
    from .matters.routes import matters_bp
    from .mcp.routes import mcp_bp
    from .mood.routes import mood_bp
    from .projects.routes import projects_bp
    from .tasks.routes import tasks_bp
    from .time_tracking.routes import time_tracking_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(projects_bp)
    app.register_blueprint(time_tracking_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(mcp_bp)
    app.register_blueprint(integrations_bp)
    app.register_blueprint(inbox_bp)
    app.register_blueprint(tasks_bp)
    app.register_blueprint(mood_bp)
    app.register_blueprint(matters_bp)
    register_template_context(app)
    register_template_filters(app)
    register_json_error_handlers(app)
    register_login_handlers(login_manager)
    # No-op unless DEMO_MODE is set: it registers nothing on the request path.
    register_demo_mode(app)
    if should_initialize_database(app):
        run_database_migrations(app)
        initialize_database(app)

    return app


def register_template_context(app):
    """Expose shared feature flags to templates."""

    from .models import DAY_NOTE_MAX_LENGTH, TASK_TITLE_MAX_LENGTH

    # A global rather than a context value: the day sheet is an imported macro,
    # and an import without context sees the globals alone. The note input caps
    # at exactly the number the server enforces.
    app.jinja_env.globals["day_note_max_length"] = DAY_NOTE_MAX_LENGTH
    app.jinja_env.globals["task_title_max_length"] = TASK_TITLE_MAX_LENGTH
    from .tasks.routes import REPEAT_RULES, repeat_label

    app.jinja_env.globals["task_repeat_rules"] = REPEAT_RULES
    app.jinja_env.globals["task_repeat_label"] = repeat_label
    from .integrations.feeds import local_now_stamp

    app.jinja_env.globals["calendar_now"] = local_now_stamp

    @app.context_processor
    def inject_feature_flags():
        active_time_entry = None
        active_time_elapsed_seconds = 0
        active_time_elapsed_label = ""
        nav_project_groups = []
        nav_current_project = None
        if current_user.is_authenticated:
            from .time_tracking.service import active_entry_for_user, today_project_summary

            active_time_entry = active_entry_for_user(current_user.id)
            if active_time_entry:
                active_time_elapsed_seconds = today_project_summary(
                    current_user.id,
                    active_time_entry.project_id,
                )["total_seconds"]
                elapsed_minutes = active_time_elapsed_seconds // 60
                elapsed_hours = elapsed_minutes // 60
                remaining_minutes = elapsed_minutes % 60
                if elapsed_hours:
                    active_time_elapsed_label = f"{elapsed_hours}h {remaining_minutes:02d}m"
                else:
                    active_time_elapsed_label = f"{elapsed_minutes}m"

            nav_project_groups, nav_current_project = build_project_switcher_context()

        return {
            "app_version": app.config.get("APP_VERSION", "local"),
            "registration_enabled": app.config.get("REGISTRATION_ENABLED", True),
            "active_time_entry": active_time_entry,
            "active_time_elapsed_seconds": active_time_elapsed_seconds,
            "active_time_elapsed_label": active_time_elapsed_label,
            "nav_project_groups": nav_project_groups,
            "nav_current_project": nav_current_project,
        }


def build_project_switcher_context():
    """Today's slotted projects first, then everything else alphabetically.

    An archived project is off the list - it is not something to switch to and
    plan any more - with one exception: the one still sitting in a slot today.
    Archiving leaves the sessions already booked where they are, so that project
    is today's work like any other and has to be reachable from here; it shows
    under "Today" with an Archived tag and stays out of the list below.

    Runs on every authenticated render, so it stays at two queries with a fixed
    cost - today's slots, then the projects. The previous timeline-grouped
    version queried the items of each group in a loop, which grew with the
    number of sections.
    """
    from sqlalchemy import func, or_

    from .models import Project, ProjectDaySlot
    from .projects.slots import SLOTS, today_local

    try:
        # Today's slots come first: which archived projects the list has to make
        # an exception for is read off them.
        booked_today = (
            ProjectDaySlot.query.filter_by(user_id=current_user.id, slot_date=today_local()).all()
        )
        booked_today_ids = {booking.project_id for booking in booked_today}
        projects = (
            Project.query.filter(
                Project.user_id == current_user.id,
                or_(Project.is_archived.is_(False), Project.id.in_(booked_today_ids)),
            )
            .order_by(func.lower(Project.title).asc())
            .all()
        )
    except Exception:  # noqa: BLE001 - never let the nav break a page render
        return [], None

    projects_by_id = {project.id: project for project in projects}
    current_project_id = None
    if request.view_args:
        current_project_id = request.view_args.get("project_id")

    def entry(project, slot=""):
        return {
            "id": project.id,
            "title": project.title,
            "url": url_for("projects.project_detail", project_id=project.id),
            "is_starred": bool(project.is_starred),
            "is_private": bool(project.is_private),
            "is_archived": bool(project.is_archived),
            "is_current": project.id == current_project_id,
            "slot": slot,
        }

    slot_by_letter = {booking.slot: booking for booking in booked_today}
    today_entries = []
    scheduled_ids = set()
    for letter in SLOTS:
        booking = slot_by_letter.get(letter)
        project = projects_by_id.get(booking.project_id) if booking else None
        if project and project.id not in scheduled_ids:
            today_entries.append(entry(project, slot=letter))
            scheduled_ids.add(project.id)

    nav_groups = []
    if today_entries:
        nav_groups.append({"name": "Today", "projects": today_entries, "is_backlog": False})

    # Everything else, bar the archived: they are only ever in this list through
    # a slot today, and that has just been taken care of above.
    rest = [
        entry(project)
        for project in projects
        if project.id not in scheduled_ids and not project.is_archived
    ]
    if rest:
        nav_groups.append(
            {
                "name": "All projects" if today_entries else "",
                "projects": rest,
                "is_backlog": False,
            }
        )

    current_project = projects_by_id.get(current_project_id)
    current = (
        {"id": current_project.id, "title": current_project.title}
        if current_project
        else None
    )
    return nav_groups, current


def register_json_error_handlers(app):
    """Return JSON errors for fetch requests instead of HTML error pages."""

    @app.errorhandler(404)
    def not_found_error(error):
        if wants_json_response():
            return jsonify({"ok": False, "message": "This resource was not found."}), 404
        return error

    @app.errorhandler(500)
    def internal_error(error):
        if wants_json_response():
            return jsonify({"ok": False, "message": "A server error occurred while saving."}), 500
        return error

    @app.errorhandler(429)
    def too_many_requests(error):
        # Raised by the login view alone, so a browser is sent back to that form
        # with the message rather than to a bare error page.
        from flask import flash, g

        message = (
            "Too many failed sign-in attempts. "
            f"Try again in {describe_wait(getattr(g, 'login_lock_seconds', 0))}."
        )
        if wants_json_response():
            return jsonify({"ok": False, "message": message}), 429

        flash(message, "danger")
        return redirect_to_login_page()


def register_login_handlers(manager):
    @manager.unauthorized_handler
    def unauthorized():
        if wants_json_response():
            return jsonify({"ok": False, "message": "Session expired. Please log in again."}), 401
        return redirect_to_login()


def redirect_to_login():
    from flask import redirect

    login_url = url_for(login_manager.login_view, next=request.url)
    return redirect(login_url)


def describe_wait(seconds):
    """Round the remaining lock up to whole minutes, which is all it promises."""
    if seconds <= 60:
        return "a minute"

    minutes = -(-seconds // 60)
    return f"{minutes} minutes"


def redirect_to_login_page():
    from flask import redirect

    return redirect(url_for(login_manager.login_view))


def wants_json_response():
    return (
        request.headers.get("X-Requested-With") in {"XMLHttpRequest", "fetch"}
        or request.accept_mimetypes.best == "application/json"
    )


def should_initialize_database(app):
    """
    Keep local first-run bootstrap, but stay out of the way of Flask-Migrate.

    `flask db ...` commands should operate on the raw schema state instead of
    triggering automatic table creation before Alembic can inspect the models.
    """
    if app.config.get("SKIP_DB_BOOTSTRAP"):
        return False
    if os.environ.get("SKIP_DB_BOOTSTRAP") == "1":
        return False

    return True


def register_template_filters(app):
    """Register shared Jinja filters used across the UI."""

    @app.template_filter("markdown")
    def markdown_filter(value):
        return render_markdown(value)

    @app.template_filter("project_markdown")
    def project_markdown_filter(value):
        return render_project_markdown(value)

    @app.template_filter("without_repeated_title")
    def without_repeated_title_filter(value, title):
        return strip_repeated_title(value, title)

    @app.template_filter("naturaltime")
    def naturaltime_filter(value):
        if not value:
            return ""

        current_time = datetime.now(timezone.utc)
        timestamp = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        seconds = int(max((current_time - timestamp).total_seconds(), 0))

        if seconds < 10:
            return "just now"
        if seconds < 60:
            return f"{seconds} seconds ago"

        minutes = seconds // 60
        if minutes == 1:
            return "1 minute ago"
        if minutes < 60:
            return f"{minutes} minutes ago"

        hours = minutes // 60
        if hours == 1:
            return "1 hour ago"
        if hours < 24:
            return f"{hours} hours ago"

        days = hours // 24
        if days == 1:
            return "1 day ago"
        if days < 30:
            return f"{days} days ago"

        months = days // 30
        if months == 1:
            return "1 month ago"
        if months < 12:
            return f"{months} months ago"

        years = days // 365
        return "1 year ago" if years == 1 else f"{years} years ago"


def run_database_migrations(app):
    """
    Apply pending Alembic migrations automatically so local development
    (`flask --app run.py run`) doesn't need a manual `flask db upgrade` step.

    Docker already runs `flask db upgrade` once in docker-entrypoint.sh before
    starting Gunicorn, so this is skipped there via SKIP_DB_BOOTSTRAP to avoid
    every worker process racing to apply migrations at the same time.
    """
    from alembic.migration import MigrationContext

    with app.app_context():
        table_names = inspect(db.engine).get_table_names()

        with db.engine.connect() as connection:
            current_revision = MigrationContext.configure(connection).get_current_revision()

        if current_revision is None and table_names:
            # Existing local database predates Alembic tracking. Its schema is
            # kept compatible by the ad-hoc bootstrap below, so mark it as
            # being at the latest migration instead of replaying every
            # migration's upgrade() against tables that already exist.
            stamp_migrations()
            return

        apply_migrations()


def initialize_database(app):
    """
    Create tables automatically when the configured database is empty.

    This keeps first-run local setup simple while still allowing the project
    to adopt migrations as it grows.
    """
    from .models import CalendarFeed, DayNote, ProjectTimeEntry, ProjectTimelineGroup, ProjectTimelineItem

    with app.app_context():
        inspector = inspect(db.engine)
        table_names = inspector.get_table_names()

        if not table_names:
            # Only create tables for a brand-new database.
            # Once tables exist, we leave schema changes to migrations.
            db.create_all()
            return

        if "projects" in table_names:
            project_columns = {column["name"] for column in inspector.get_columns("projects")}
            if "updated_at" not in project_columns:
                # Lightweight compatibility step for older local SQLite files.
                db.session.execute(text("ALTER TABLE projects ADD COLUMN updated_at DATETIME"))
                db.session.execute(
                    text("UPDATE projects SET updated_at = created_at WHERE updated_at IS NULL")
                )
                db.session.commit()
            if "is_starred" not in project_columns:
                db.session.execute(
                    text(
                        "ALTER TABLE projects ADD COLUMN is_starred BOOLEAN "
                        "DEFAULT 0 NOT NULL"
                    )
                )
                db.session.commit()
            if "archived_long_goal" not in project_columns:
                db.session.execute(
                    text(
                        "ALTER TABLE projects ADD COLUMN archived_long_goal TEXT "
                        "DEFAULT '' NOT NULL"
                    )
                )
                db.session.commit()
            if "is_archived" not in project_columns:
                db.session.execute(
                    text(
                        "ALTER TABLE projects ADD COLUMN is_archived BOOLEAN "
                        "DEFAULT 0 NOT NULL"
                    )
                )
                db.session.commit()
            if "is_private" not in project_columns:
                db.session.execute(
                    text(
                        "ALTER TABLE projects ADD COLUMN is_private BOOLEAN "
                        "DEFAULT 0 NOT NULL"
                    )
                )
                db.session.commit()

        if "users" in table_names:
            user_columns = {column["name"] for column in inspector.get_columns("users")}
            if "session_token" not in user_columns:
                # Pre-Alembic local databases are stamped at head rather than
                # migrated, so the column has to be added here as well.
                import secrets

                db.session.execute(
                    text(
                        "ALTER TABLE users ADD COLUMN session_token VARCHAR(64) "
                        "DEFAULT '' NOT NULL"
                    )
                )
                for row in db.session.execute(text("SELECT id FROM users")).fetchall():
                    db.session.execute(
                        text("UPDATE users SET session_token = :token WHERE id = :id"),
                        {"token": secrets.token_hex(32), "id": row.id},
                    )
                db.session.commit()

        if "project_timeline_groups" not in table_names:
            ProjectTimelineGroup.__table__.create(bind=db.engine)
        else:
            timeline_group_columns = {column["name"] for column in inspector.get_columns("project_timeline_groups")}
            if "is_backlog" not in timeline_group_columns:
                db.session.execute(
                    text(
                        "ALTER TABLE project_timeline_groups ADD COLUMN is_backlog BOOLEAN "
                        "DEFAULT 0 NOT NULL"
                    )
                )
                db.session.commit()

        if "project_timeline_items" not in table_names:
            ProjectTimelineItem.__table__.create(bind=db.engine)
        else:
            timeline_item_columns = {column["name"] for column in inspector.get_columns("project_timeline_items")}
            if "is_private" not in timeline_item_columns:
                db.session.execute(
                    text(
                        "ALTER TABLE project_timeline_items ADD COLUMN is_private BOOLEAN "
                        "DEFAULT 0 NOT NULL"
                    )
                )
                db.session.commit()

        # A local database that predates Alembic is stamped at head rather than
        # migrated, so a table added by a migration has to be created here too.
        if "day_notes" not in table_names:
            DayNote.__table__.create(bind=db.engine)

        if "calendar_feeds" not in table_names:
            CalendarFeed.__table__.create(bind=db.engine)

        if "project_time_entries" not in table_names:
            ProjectTimeEntry.__table__.create(bind=db.engine)
        else:
            time_entry_columns = inspector.get_columns("project_time_entries")
            time_entry_column_names = {column["name"] for column in time_entry_columns}
            if "project_title_snapshot" not in time_entry_column_names:
                db.session.execute(
                    text("ALTER TABLE project_time_entries ADD COLUMN project_title_snapshot VARCHAR(150)")
                )
                db.session.execute(
                    text(
                        "UPDATE project_time_entries SET project_title_snapshot = ("
                        "SELECT title FROM projects WHERE projects.id = project_time_entries.project_id"
                        ") WHERE project_title_snapshot IS NULL AND project_id IS NOT NULL"
                    )
                )
                db.session.commit()

            project_id_column = next(
                column for column in time_entry_columns if column["name"] == "project_id"
            )
            if not project_id_column["nullable"]:
                _allow_null_time_entry_project_id(db)


def _allow_null_time_entry_project_id(db):
    """
    Relax project_time_entries.project_id to nullable so deleting a project
    orphans its time entries instead of failing/cascading. SQLite has no
    ALTER COLUMN, so the table is rebuilt; other dialects can alter in place.
    """
    if db.engine.dialect.name == "sqlite":
        db.session.execute(text("ALTER TABLE project_time_entries RENAME TO project_time_entries_old"))
        db.session.execute(
            text(
                """
                CREATE TABLE project_time_entries (
                    id INTEGER NOT NULL PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    project_id INTEGER,
                    started_at DATETIME NOT NULL,
                    ended_at DATETIME,
                    description TEXT,
                    project_title_snapshot VARCHAR(150),
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL,
                    FOREIGN KEY(project_id) REFERENCES projects (id),
                    FOREIGN KEY(user_id) REFERENCES users (id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "INSERT INTO project_time_entries "
                "(id, user_id, project_id, started_at, ended_at, description, "
                "project_title_snapshot, created_at, updated_at) "
                "SELECT id, user_id, project_id, started_at, ended_at, description, "
                "project_title_snapshot, created_at, updated_at "
                "FROM project_time_entries_old"
            )
        )
        db.session.execute(text("DROP TABLE project_time_entries_old"))
        db.session.execute(
            text(
                "CREATE INDEX ix_project_time_entries_user_project_started "
                "ON project_time_entries (user_id, project_id, started_at)"
            )
        )
        db.session.execute(
            text("CREATE INDEX ix_project_time_entries_user_ended ON project_time_entries (user_id, ended_at)")
        )
    else:
        db.session.execute(text("ALTER TABLE project_time_entries ALTER COLUMN project_id DROP NOT NULL"))
    db.session.commit()
