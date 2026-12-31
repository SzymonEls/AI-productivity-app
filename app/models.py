import secrets
from datetime import datetime, timezone

from flask_login import UserMixin
from sqlalchemy import func
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db, login_manager


# Half an hour is the default a new account gets; the bounds are what the
# Integrations page will accept, with five minutes low enough to feel live and a
# day high enough to mean "only when I ask".
DEFAULT_REFRESH_MINUTES = 30
MIN_REFRESH_MINUTES = 5
MAX_REFRESH_MINUTES = 1440

# Which User column holds each kind of MCP credential.
_MCP_CREDENTIAL_COLUMNS = {"token": "mcp_token", "url": "mcp_url_secret"}
MCP_CREDENTIAL_KINDS = tuple(_MCP_CREDENTIAL_COLUMNS)


class User(UserMixin, db.Model):
    """Authenticated user model."""

    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    # Part of what the session and "remember me" cookies carry, so replacing it
    # invalidates every cookie already handed out. See get_id() below.
    session_token = db.Column(
        db.String(64), nullable=False, default=lambda: secrets.token_hex(32)
    )
    # Bearer credential for the JSON API the menu bar app talks to. Separate
    # from session_token on purpose: changing a password throws the browsers
    # out, and a desktop app that keeps working through that is the point.
    api_token = db.Column(
        db.String(64), nullable=False, default=lambda: secrets.token_urlsafe(32)
    )
    # The two ways Claude reaches the MCP endpoint, each switched off (None)
    # until it is turned on from the account page, and each retired on its own:
    # a bearer token for Claude Code, and a secret inside the URL for a claude.ai
    # connector, which has nowhere to put a header. Apart from api_token so that
    # cutting Claude off leaves the menu bar app signed in.
    mcp_token = db.Column(db.String(64), nullable=True, unique=True, index=True)
    mcp_url_secret = db.Column(db.String(64), nullable=True, unique=True, index=True)
    # How stale a subscribed calendar may get before the schedule page goes and
    # re-reads it. On the user rather than in the config file: it is a taste
    # ("how live does this have to feel") and it is set from the Integrations
    # page, not by whoever deploys the app.
    calendar_refresh_minutes = db.Column(
        db.Integer, nullable=False, default=DEFAULT_REFRESH_MINUTES
    )
    # The home page's "Not scheduled" widget, switched off in App settings. Here
    # rather than in localStorage like the rest of that window, so that it holds
    # on every device and Claude can see and change it too.
    is_not_scheduled_hidden = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    projects = db.relationship(
        "Project",
        back_populates="owner",
        cascade="all, delete-orphan",
        lazy=True,
    )
    timeline_groups = db.relationship(
        "ProjectTimelineGroup",
        back_populates="owner",
        cascade="all, delete-orphan",
        lazy=True,
        order_by=lambda: ProjectTimelineGroup.position,
    )
    timeline_items = db.relationship(
        "ProjectTimelineItem",
        back_populates="owner",
        cascade="all, delete-orphan",
        lazy=True,
    )
    time_entries = db.relationship(
        "ProjectTimeEntry",
        back_populates="owner",
        cascade="all, delete-orphan",
        lazy=True,
        order_by=lambda: ProjectTimeEntry.started_at.desc(),
    )
    day_slots = db.relationship(
        "ProjectDaySlot",
        back_populates="owner",
        cascade="all, delete-orphan",
        lazy=True,
        order_by=lambda: (ProjectDaySlot.slot_date, ProjectDaySlot.slot),
    )
    day_notes = db.relationship(
        "DayNote",
        back_populates="owner",
        cascade="all, delete-orphan",
        lazy=True,
        order_by=lambda: (DayNote.note_date, DayNote.created_at, DayNote.id),
    )
    inbox_items = db.relationship(
        "InboxItem",
        back_populates="owner",
        cascade="all, delete-orphan",
        lazy=True,
        # Newest first: the inbox is a queue you empty from the top, and the
        # thought you just dictated is the one you are still thinking about.
        order_by=lambda: (InboxItem.created_at.desc(), InboxItem.id.desc()),
    )
    mood_ratings = db.relationship(
        "MoodRating",
        back_populates="owner",
        cascade="all, delete-orphan",
        lazy=True,
        order_by=lambda: MoodRating.rating_date,
    )
    tasks = db.relationship(
        "Task",
        back_populates="owner",
        cascade="all, delete-orphan",
        lazy=True,
        order_by=lambda: (Task.due_date, Task.created_at, Task.id),
    )
    calendar_feeds = db.relationship(
        "CalendarFeed",
        back_populates="owner",
        cascade="all, delete-orphan",
        lazy=True,
        order_by=lambda: (CalendarFeed.created_at, CalendarFeed.id),
    )

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)
        # A new password must not leave the old sessions signed in - on a shared
        # or stolen device, changing the password is exactly how you throw the
        # other party out. Flask-Login writes get_id() into both cookies, so a
        # fresh token here is enough to make every one of them fail to load.
        self.session_token = secrets.token_hex(32)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def regenerate_api_token(self):
        """Issue a new API token, which retires the one handed out before it.

        The old value is overwritten rather than kept alongside, so a token
        that leaked stops working the moment this is called.
        """
        self.api_token = secrets.token_urlsafe(32)
        return self.api_token

    def regenerate_mcp_credential(self, kind):
        """Turn one MCP credential on, or replace it - the old value stops working.

        ``kind`` is "token" (the bearer token) or "url" (the secret in the URL).
        """
        value = secrets.token_urlsafe(32)
        setattr(self, _MCP_CREDENTIAL_COLUMNS[kind], value)
        return value

    def disable_mcp_credential(self, kind):
        """Switch one MCP credential off; the other one keeps working."""
        setattr(self, _MCP_CREDENTIAL_COLUMNS[kind], None)

    def get_id(self):
        """Identify the session by user *and* password generation.

        UserMixin would return the bare primary key, which stays the same for
        the life of the account and so keeps every cookie ever issued valid.
        """
        return f"{self.id}:{self.session_token}"


class Project(db.Model):
    """Project model kept intentionally small for easy expansion later."""

    __tablename__ = "projects"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    title = db.Column(db.String(150), nullable=False)
    short_goal = db.Column(db.Text, nullable=False)
    long_goal = db.Column(db.Text, nullable=False)
    archived_long_goal = db.Column(db.Text, nullable=False, default="")
    is_starred = db.Column(db.Boolean, default=False, nullable=False)
    is_private = db.Column(db.Boolean, default=False, nullable=False)
    is_archived = db.Column(db.Boolean, default=False, nullable=False)
    # The project this one cannot move on without: a milestone of that one
    # (``waiting_for_note`` says which) has to be reached first. One at most, so
    # the projects waiting on each other form trees, never a web. SQLite does
    # not enforce the key here, so deleting the other project clears it by hand
    # (``delete_project``).
    waiting_for_project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=True)
    waiting_for_note = db.Column(db.String(200), nullable=False, default="")
    # The project's deadline (a day in CALENDAR_TIMEZONE, like a slot's), which
    # the next session has to come before. Booking too late is allowed with a
    # warning; ticking a session done meets it, and clears it.
    session_deadline = db.Column(db.Date, nullable=True)
    # How long before the deadline the session has to be: off, it may still
    # happen on the deadline day itself; on, the day before at the latest.
    # ``last_session_day`` in projects/slots.py turns the two into one day.
    session_deadline_day_before = db.Column(
        db.Boolean, nullable=False, default=False, server_default=db.false()
    )
    # An optional hour on that day, for the blocks to print next to it. Only
    # ever set together with the date; the slots carry no clock time, so being
    # late is still decided by the day alone.
    session_deadline_time = db.Column(db.Time, nullable=True)
    # The fewest sessions a week the project should get - a fraction too: 0.5
    # is one every two weeks, 0.25 one every four. A session booked so long
    # after the one before it that the project falls below this is flagged red
    # with a "!" (``is_behind_frequency`` in projects/slots.py).
    sessions_per_week = db.Column(db.Float, nullable=False, default=1.0, server_default="1")
    # Set by a session marked failed, cleared by one marked done - or by hand,
    # in the project's settings. While it is on, every session still to come is
    # flagged with the full "!!", whatever its postponement count.
    is_problematic = db.Column(db.Boolean, default=False, nullable=False)
    # A group of projects planned as one: it is booked, moved and warned about
    # like any project, and its session is worked through project by project
    # (``ProjectDaySlot.done_member_ids``). See app/projects/groups.py.
    is_group = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    # The group this project is planned with, or None. One group at most, and
    # a group is never itself a member. Like ``waiting_for_project_id``, SQLite
    # does not enforce the key, so deleting a group lets its members go by hand.
    group_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=True)
    # A label typed in the settings that only the All projects table uses:
    # projects with the same one are listed together under it, the way a
    # group's are. Unlike ``group_id`` it changes nothing about planning.
    list_group = db.Column(db.String(80), nullable=False, default="", server_default="")
    # New plan mode: every "# " section of the plan but the last is a
    # mini-project with a deadline and a count of sessions of its own
    # (``ProjectMiniProject``); the last stays a plain list. Switched in the
    # settings, see app/projects/mini_projects.py.
    is_new_plan_mode = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    # A matter rather than a project: one thing to see through, with a plan,
    # a count of sessions it needs and an optional deadline, which is either
    # OK or needs attention (app/matters/service.py). It is a project row so
    # its sessions, timer, deadline and waiting are the project's own; the
    # project lists leave matters out. Marking one done archives it.
    is_matter = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    # A matter's sessions it takes, all told. Unused for a project.
    sessions_needed = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    # A matter put off: until this day (in CALENDAR_TIMEZONE) it asks for
    # nothing, so it is OK. None when it is not put off.
    postponed_until = db.Column(db.Date, nullable=True)
    # How often a matter has been put off to a later day than before. From the
    # third time on it carries a "Close?" badge (CLOSE_AFTER_POSTPONES in
    # app/matters/service.py): something postponed that often may be better
    # closed than kept. Unused for a project.
    postpone_count = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    # When a matter was marked done (UTC); None while it is open.
    done_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    owner = db.relationship("User", back_populates="projects")
    mini_projects = db.relationship(
        "ProjectMiniProject",
        back_populates="project",
        cascade="all, delete-orphan",
        lazy=True,
        order_by=lambda: ProjectMiniProject.position,
    )
    group = db.relationship(
        "Project",
        remote_side=[id],
        foreign_keys=[group_id],
        back_populates="members",
    )
    members = db.relationship(
        "Project",
        foreign_keys=[group_id],
        back_populates="group",
        lazy=True,
        order_by=lambda: func.lower(Project.title),
    )

    @property
    def active_group(self):
        """The group this project is planned with, unless that group is archived.

        An archived group is out of the planning, so its members are back on
        their own: in the Not scheduled list, in the picker, without the tabs.
        """
        group = self.group
        if group is None or group.is_archived or not group.is_group:
            return None
        return group

    @property
    def active_members(self):
        """A group's members that are still in the planning, by title."""
        if not self.is_group:
            return []
        return [member for member in self.members if not member.is_archived]
    waiting_for = db.relationship(
        "Project",
        remote_side=[id],
        foreign_keys=[waiting_for_project_id],
        back_populates="waited_on_by",
    )
    waited_on_by = db.relationship(
        "Project",
        foreign_keys=[waiting_for_project_id],
        back_populates="waiting_for",
        lazy=True,
        order_by=lambda: Project.title,
    )
    timeline_items = db.relationship(
        "ProjectTimelineItem",
        back_populates="project",
        cascade="all, delete-orphan",
        lazy=True,
    )
    time_entries = db.relationship(
        "ProjectTimeEntry",
        back_populates="project",
        lazy=True,
        order_by=lambda: ProjectTimeEntry.started_at.desc(),
    )
    day_slots = db.relationship(
        "ProjectDaySlot",
        back_populates="project",
        cascade="all, delete-orphan",
        lazy=True,
    )


class ProjectTimeEntry(db.Model):
    """A server-side work timer session for a project.

    ``project_id`` is nullable and has no delete cascade: deleting a project
    orphans its time entries instead of destroying them, so tracked history
    survives. ``project_title_snapshot`` preserves the project's name for
    display once the link is gone.
    """

    __tablename__ = "project_time_entries"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=True)
    started_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    ended_at = db.Column(db.DateTime, nullable=True)
    description = db.Column(db.Text, nullable=True)
    project_title_snapshot = db.Column(db.String(150), nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    owner = db.relationship("User", back_populates="time_entries")
    project = db.relationship("Project", back_populates="time_entries")

    @property
    def display_project_title(self):
        if self.project:
            return self.project.title
        return self.project_title_snapshot or "Unknown project"


class ProjectTimelineGroup(db.Model):
    """User-owned group on the project timeline."""

    __tablename__ = "project_timeline_groups"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    name = db.Column(db.String(150), nullable=True)
    position = db.Column(db.Integer, default=0, nullable=False)
    is_backlog = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    owner = db.relationship("User", back_populates="timeline_groups")
    items = db.relationship(
        "ProjectTimelineItem",
        back_populates="group",
        cascade="all, delete-orphan",
        lazy=True,
        order_by=lambda: ProjectTimelineItem.position,
    )


class ProjectTimelineItem(db.Model):
    """Project or custom note placed inside a project timeline group."""

    __tablename__ = "project_timeline_items"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    group_id = db.Column(db.Integer, db.ForeignKey("project_timeline_groups.id"), nullable=False)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=True)
    item_type = db.Column(db.String(20), nullable=False)
    title = db.Column(db.String(180), nullable=True)
    body = db.Column(db.Text, nullable=True)
    is_private = db.Column(db.Boolean, default=False, nullable=False)
    position = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    owner = db.relationship("User", back_populates="timeline_items")
    group = db.relationship("ProjectTimelineGroup", back_populates="items")
    project = db.relationship("Project", back_populates="timeline_items")


class ProjectDaySlot(db.Model):
    """One project booked into one of a day's three slots.

    Slots are A, B and the optional C. The unique constraint is what actually
    guarantees "at most one project per slot"; the service layer only adds the
    rule that a project may hold at most one slot a day.
    Unlike ``ProjectTimeEntry``, this cascades from ``Project``: a slot left
    behind by a deleted project is an empty booking, not history worth keeping.
    """

    __tablename__ = "project_day_slots"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)
    slot_date = db.Column(db.Date, nullable=False)
    slot = db.Column(db.String(1), nullable=False)
    # Marks that day's session as finished. It lives on the slot, not the
    # project, so it resets by itself tomorrow - that is a different row.
    is_done = db.Column(db.Boolean, default=False, nullable=False)
    # The other way a session can end: it was meant to happen and did not work
    # out. Never set together with ``is_done``; marking it also marks the
    # project problematic (``Project.is_problematic``).
    is_failed = db.Column(db.Boolean, default=False, nullable=False)
    # For a group's session: the ids of the members finished in it so far,
    # which is what "2/3" counts. Like ``is_done`` it belongs to the day, so a
    # move to another date empties it. None and [] mean the same.
    done_member_ids = db.Column(db.JSON, nullable=True)
    # How often this session has been pushed onto a later day, which is what
    # colours the block on the schedule. It belongs to the booking rather than
    # to the project on purpose: freeing the block and booking the project again
    # is a new plan, and a new plan starts from nothing being late.
    postponed_count = db.Column(db.Integer, default=0, nullable=False)
    # In new plan mode, the mini-project this session counted towards when it
    # was ticked done - so reopening it takes the right one back. None when it
    # is not done or counted towards none.
    mini_project_id = db.Column(db.Integer, db.ForeignKey("project_mini_projects.id"), nullable=True)
    # In new plan mode, the mini-project this session was planned for, when it
    # was booked for one rather than for the whole project. It shows the
    # mini-project's title on the block and is what a done session counts
    # towards. Unlike ``mini_project_id`` it stays when the session is reopened.
    planned_mini_project_id = db.Column(
        db.Integer, db.ForeignKey("project_mini_projects.id"), nullable=True
    )
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    owner = db.relationship("User", back_populates="day_slots")
    project = db.relationship("Project", back_populates="day_slots")
    planned_mini_project = db.relationship("ProjectMiniProject", foreign_keys=[planned_mini_project_id])

    __table_args__ = (
        db.UniqueConstraint("user_id", "slot_date", "slot", name="uq_project_day_slot"),
        db.Index("ix_project_day_slots_user_date", "user_id", "slot_date"),
        db.Index("ix_project_day_slots_project_date", "project_id", "slot_date"),
    )


class ProjectMiniProject(db.Model):
    """One section of a plan in new plan mode, with what the plan text lacks.

    The section's text stays in ``Project.long_goal``; this row only carries
    the deadline, the sessions it needs and when it was first seen. It is tied
    to its section by heading title and position (``sync_mini_projects`` in
    app/projects/mini_projects.py), since a heading has no id of its own.
    The sessions done are counted, never stored: the done bookings credited
    to it (``ProjectDaySlot.mini_project_id``).
    """

    __tablename__ = "project_mini_projects"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)
    position = db.Column(db.Integer, nullable=False, default=0)
    title = db.Column(db.String(300), nullable=False, default="")
    deadline = db.Column(db.Date, nullable=True)
    sessions_needed = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    project = db.relationship("Project", back_populates="mini_projects")

    __table_args__ = (db.Index("ix_project_mini_projects_project", "project_id", "position"),)


# A day sheet is narrow and a note is a line on it rather than a paragraph; the
# limit is on the column and checked again when a note is saved.
DAY_NOTE_MAX_LENGTH = 200


class DayNote(db.Model):
    """One line of notes against one day, kept under that day's three blocks.

    A day holds a list of these rather than one block of free text: the sheet
    renders them as a list, and a single row is what the + adds and the × takes
    away. Nothing about a note is unique - a day takes as many as get written -
    so their order is the order they were written in.

    Unlike a booking, a note belongs to no project and so is never cascaded away
    by one: it describes the day, not the work planned on it, and outlives
    whatever was booked there. It goes when it is deleted, or with the account.
    """

    __tablename__ = "day_notes"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    note_date = db.Column(db.Date, nullable=False)
    body = db.Column(db.String(DAY_NOTE_MAX_LENGTH), nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    owner = db.relationship("User", back_populates="day_notes")

    __table_args__ = (
        db.Index("ix_day_notes_user_date", "user_id", "note_date"),
    )


# A captured thought is a sentence or two dictated on the way somewhere, not an
# essay: long enough for a paragraph, short enough that the widget stays a list.
# Checked on the column and again where an item is saved.
INBOX_ITEM_MAX_LENGTH = 2000


class InboxItem(db.Model):
    """One thought captured before it was decided which project it belongs to.

    The whole point is that capturing and filing are separate moments. Phone in
    hand you have a sentence and no patience for picking a project; at the desk
    you have the list in front of you and the choice is obvious. So an item
    holds nothing but the text and waits on the home page until a project is
    chosen for it.

    Deliberately not a project's field and not a DayNote: it belongs to no
    project yet - that is its defining state - and to no day either, since when
    a thought was had says nothing about where it goes. Filing one adds the
    text to ``Project.long_goal`` as a to-do and deletes the row, so the inbox is only
    ever a queue: nothing that has been filed is kept here as well.
    """

    __tablename__ = "inbox_items"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    body = db.Column(db.String(INBOX_ITEM_MAX_LENGTH), nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    owner = db.relationship("User", back_populates="inbox_items")

    __table_args__ = (
        db.Index("ix_inbox_items_user", "user_id"),
    )


# The scale a day's mood is rated on: 1 is a bad day, 5 a great one.
MOOD_MIN = 1
MOOD_MAX = 5


class MoodRating(db.Model):
    """How one day felt, on a 1-5 scale.

    One row per user and day, enforced by the unique constraint: rating the day
    again rewrites the score rather than adding a second one, so the average
    over a week is an average of days, never of how often the button was
    pressed. The day is a date in CALENDAR_TIMEZONE, like a slot's.
    """

    __tablename__ = "mood_ratings"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    rating_date = db.Column(db.Date, nullable=False)
    score = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    owner = db.relationship("User", back_populates="mood_ratings")

    __table_args__ = (
        db.UniqueConstraint("user_id", "rating_date", name="uq_mood_rating_day"),
    )


# A task is a line to tick off, not a document: long enough for a sentence with
# a detail in it, short enough to fit a day sheet. Checked on the column and
# again where a task is saved.
TASK_TITLE_MAX_LENGTH = 300


class Task(db.Model):
    """One thing to do, optionally on a day.

    Not a DayNote: a note says something about a day and has no state, while a
    task is either done or still to do, and the day it sits on is a plan that
    gets moved - to tomorrow, to the weekend - far more often than a note ever
    is. Nor a booking: it belongs to no project and no slot, so a day takes as
    many as get written.

    ``due_date`` is a calendar day in CALENDAR_TIMEZONE, the way a slot's date
    is, and None means "some day": the task is on the list but on no sheet.
    ``done_at`` is when it was ticked off, kept so the finished ones can be
    listed newest first; it goes back to None when a task is reopened.
    """

    __tablename__ = "tasks"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    title = db.Column(db.String(TASK_TITLE_MAX_LENGTH), nullable=False)
    due_date = db.Column(db.Date, nullable=True)
    is_done = db.Column(db.Boolean, default=False, nullable=False)
    done_at = db.Column(db.DateTime, nullable=True)
    # How the task comes back once it is ticked off - one of REPEAT_RULES in
    # app/tasks/routes.py, "weeks:N" for every N weeks, or None for a task done
    # once. Only ever one row of a
    # repeating task is open: ticking it off writes the next one, on the next
    # date, instead of the calendar carrying every occurrence in advance.
    repeat_rule = db.Column(db.String(20), nullable=True)
    # The task this one was written by, when it is the next occurrence of a
    # repeating one. Read when that earlier one is reopened: a tick taken back
    # takes back the occurrence it wrote. A plain id rather than a foreign key -
    # the earlier row may be deleted and this one must not care.
    previous_task_id = db.Column(db.Integer, nullable=True)
    # The block of its day the task takes in place of a session - "A", "B",
    # "C" - or None for a task that sits in the day's list. Only meaningful
    # with a due_date. Not part of project_day_slots' unique constraint, so
    # "one thing per block" across bookings and tasks is kept by
    # app/projects/slots.py (block_holder) rather than by the schema.
    slot = db.Column(db.String(1), nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    owner = db.relationship("User", back_populates="tasks")

    __table_args__ = (
        db.Index("ix_tasks_user_due", "user_id", "due_date"),
    )


class CalendarFeed(db.Model):
    """One subscribed iCal URL, and the last copy of it we managed to fetch.

    The whole integration: a URL the user pastes in, read on a timer and mirrored
    into the day sheets. Nothing is ever sent back to the calendar, so a "public"
    and a "private" iCal address are the same thing here - the secret one just
    shows more.

    The body is cached rather than the events parsed out of it. Which occurrences
    a page needs depends on the days it is showing, so the text is kept as it
    arrived and expanded per page; it also means a feed that stops answering
    keeps showing what it last said instead of emptying the sheets.

    ``checked_at`` is every attempt and ``fetched_at`` only the ones that worked:
    a feed that 404s must not be retried on every page render, and the page has
    to be able to say how old what it is showing really is.
    """

    __tablename__ = "calendar_feeds"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    url = db.Column(db.String(2000), nullable=False)
    is_enabled = db.Column(db.Boolean, default=True, nullable=False)
    # One line a day instead of one per event: the calendar's name and the span
    # from its first start to its last end - "Classes 08:00–16:00" rather than
    # eight lectures the sheet has no room for.
    is_grouped = db.Column(db.Boolean, default=False, nullable=False)
    cached_ics = db.Column(db.Text, nullable=False, default="")
    checked_at = db.Column(db.DateTime, nullable=True)
    fetched_at = db.Column(db.DateTime, nullable=True)
    last_error = db.Column(db.String(255), nullable=False, default="")
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    owner = db.relationship("User", back_populates="calendar_feeds")

    __table_args__ = (
        db.Index("ix_calendar_feeds_user", "user_id"),
    )


class LoginAttempt(db.Model):
    """One failed sign-in, remembered only for as long as it locks the door.

    Kept in the database rather than in the process on purpose. Gunicorn runs
    several workers, and a counter held in memory belongs to one of them: a
    limit of three would really be three per worker, and which worker answers
    is up to the operating system. A table is the one place all of them share.
    """

    __tablename__ = "login_attempts"

    id = db.Column(db.Integer, primary_key=True)
    # "ip:203.0.113.1" or "email:someone@example.com". One failure writes a row
    # for both, so a single wrong password spends the caller's budget and the
    # account's at the same time.
    scope = db.Column(db.String(255), nullable=False)
    failed_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        db.Index("ix_login_attempts_scope_failed_at", "scope", "failed_at"),
    )


@login_manager.user_loader
def load_user(session_id):
    """Load the user only if the cookie's token still matches the stored one.

    Cookies written before this field existed carry a bare id and no token;
    they fail the comparison below, which signs those sessions out once.
    """
    raw_id, _, token = str(session_id).partition(":")
    try:
        user = User.query.get(int(raw_id))
    except ValueError:
        return None

    if user is None or not secrets.compare_digest(token, user.session_token or ""):
        return None

    return user
