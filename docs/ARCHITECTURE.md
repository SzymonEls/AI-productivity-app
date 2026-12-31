# Architecture

A Flask web app for managing productivity: projects with goals (Markdown), three project slots
per day, a timeline, and time tracking. Data lives in SQLite (a single file).

## Startup

- The app is assembled by the factory function `create_app()` in [app/__init__.py:15](../app/__init__.py#L15).
  The ready object is created in [run.py:4](../run.py#L4) (`app = create_app()`), and Gunicorn uses it (`run:app`).
- Settings live in the `Config` class in [config.py:57](../config.py#L57), read from `.env` files
  (`app/instance/.env`, then `.env` in the repo root — [config.py:12-13](../config.py#L12-L13)).
- The extensions (`db`, `login_manager`, `migrate`) are shared objects in [app/extensions.py](../app/extensions.py),
  attached to the app in [app/__init__.py:27-29](../app/__init__.py#L27-L29).
- **On startup the app updates the database itself** ([app/__init__.py:47-49](../app/__init__.py#L47-L49)).
  On a server (Docker) this is disabled via `SKIP_DB_BOOTSTRAP=1`. Details in "Non-obvious things".

## Directory map

| Path | What it does |
|---|---|
| [app/__init__.py](../app/__init__.py) | Assembles the app; error handling, Jinja filters, database update at startup. |
| [config.py](../config.py) | Settings and reading environment variables from `.env`. |
| [app/extensions.py](../app/extensions.py) | Shared Flask extension objects. |
| [app/models.py](../app/models.py) | Definitions of all database tables + loading the session user. |
| [app/markdown_utils.py](../app/markdown_utils.py) | Markdown → HTML conversion with extras (checkboxes, colored sections, `#tags` painted inside list items) + `TAG_PATTERN`, the definition of a tag. |
| [app/demo.py](../app/demo.py) | Read-only demo mode (`DEMO_MODE`) + the `seed-demo` command. Inert when off. |
| [app/projects/slots.py](../app/projects/slots.py) | Daily A/B/C slots: date arithmetic, the one-block-a-day rule, the planner's calendar window (any run of up to six weeks, past days to read only), the calendar forwards (a month, on the schedule page) and backwards (three weeks a page, in the archive), moving a booking between blocks, taking a day off (pushing every booking from a day on one day later), whether a session is behind its project's sessions a week, marking a booked block's session done on any day (the archive ticks past ones off), the home page's health score and its two weeks of history, and the three-week figures behind the Statistics card on a project page. |
| [app/projects/day_notes.py](../app/projects/day_notes.py) | The other half of a day sheet: the list of notes under its three blocks. Reading a page's notes in one query, adding, rewriting and removing one, and moving a day's notes along with its bookings when a day is taken off. |
| [app/integrations/](../app/integrations/) | Subscribed calendars: the Integrations page (`routes.py`), fetching and caching an iCal URL (`feeds.py`) and reading the .ics itself (`ical.py`). One way only - the app never writes to a calendar. The same page imports tasks from CSV (`parse_tasks_csv`/`import_tasks` in `app/tasks/routes.py`) - see point 21 - and exports everything as a zip of Markdown files (`export.py`) - see point 28. |
| [app/tasks/](../app/tasks/) | Tasks: the Tasks page, adding/rewriting/moving/ticking off/deleting one, and the day-keyed reads the schedule, the archive and the home page use (`tasks_from`, `overdue_tasks`) plus `shift_tasks_forward` for a day off. One script, [tasks.js](../app/static/js/tasks.js), drives every list - see point 21. |
| [app/mood/](../app/mood/) | The daily mood: rating today from 1 to 5 (`POST /mood`, one row per day, rewritten when rated again), and the 7-day average the home page and the health chart read - see point 26. |
| [app/inbox/](../app/inbox/) | The inbox: capturing a thought before a project has been chosen for it, and filing one into a project's plan as a to-do. Also the one-box page the PWA shortcut opens - see point 19. |
| [app/api/](../app/api/) | Token-authenticated JSON API (`/api/v1`) for the macOS menu bar client: today's slots, and starting/stopping a timer. |
| [app/mcp/](../app/mcp/) | The MCP server Claude connects to (`/mcp`): the transport and its two credentials (`routes.py`) and the tools with the private-project rule (`tools.py`) - see point 29. |
| [app/auth/](../app/auth/) | Registration, login, logout, password change, issuing the API token and switching the two MCP credentials on and off. |
| [app/main/](../app/main/) | Home page (today's A/B/C slots, today's calendar events and day notes, unscheduled projects, health score and mood average, the inbox widget) + PWA files (manifest, service worker). |
| [app/matters/](../app/matters/) | Matters: the Matters tab, a matter's page and its actions; `service.py` holds the OK / needs attention rule, the chain and the diagram — see point 32. |
| [app/projects/](../app/projects/) | Projects: CRUD, archiving plan sections, saving the timeline, waiting for another project and its diagram. |
| [app/time_tracking/](../app/time_tracking/) | Time tracking: `routes.py` + `service.py` (time/timezone logic). |
| [app/templates/](../app/templates/), [app/static/](../app/static/) | HTML views (Jinja) and CSS/JS. |
| [app/instance/](../app/instance/) | Local `.env`, secrets, the SQLite database file (not in git). |
| [migrations/](../migrations/) | Database change history (Alembic). |

Each app feature = a blueprint package `app/<name>/` with an empty `__init__.py` and `routes.py`.
Blueprints are registered in [app/__init__.py:38-42](../app/__init__.py#L38-L42).

## Request flow

The same pattern everywhere (example: editing a project):
1. URL → a function in `routes.py`.
2. `@login_required` checks the login; the helper `_get_user_project_or_404`
   ([app/projects/routes.py:15](../app/projects/routes.py#L15)) checks it is the current user's resource.
3. Read from `request.form`, manual validation, save: `db.session.commit()` inside `try/except SQLAlchemyError` with `rollback()`.
4. Response: an HTML page (`render_template`/`redirect` + `flash`) **or** JSON (`jsonify`) when the request comes in the background (fetch).

## Data model

All tables are in [app/models.py](../app/models.py). All of them have `created_at`/`updated_at` (UTC).

- **User** — username, email (both unique), hashed password. `session_token` is half of what the
  cookies carry, so a password change invalidates them; `api_token` is the separate bearer
  credential for `/api/v1`, which a password change deliberately leaves alone.
  `mcp_token` and `mcp_url_secret` are Claude's two ways into `/mcp` (point 29): NULL is
  switched off, which is how every account starts, and each is replaced or cleared on its own.
  `calendar_refresh_minutes` is how stale a subscribed calendar may get before the schedule
  re-reads it — a taste rather than a deployment setting, so it lives here and is set on the
  Integrations page, clamped to 5…1440 both where it is saved and where it is read.
  `is_not_scheduled_hidden` switches the home page's Not scheduled widget off (App settings).
- **Project** — `title`, `short_goal`, `long_goal` (Markdown), `archived_long_goal`,
  the flags `is_starred`/`is_private`/`is_archived`. `is_archived` takes a project out of the
  planning without touching its bookings — see point 15. `is_private` is a curtain, not a permission:
  the project page always renders the plan and the thoughts wrapped in a veil, but the veil is
  only drawn while **safe mode** is on — a browser-side switch (`app-safe-mode` in localStorage,
  `data-safe-mode` on `<html>`, toggled by the shield in the navbar) that lives entirely in
  [app/templates/base.html](../app/templates/base.html) and the two CSS rules keyed on it.
  [app/static/js/private-reveal.js](../app/static/js/private-reveal.js) lifts a card for five
  minutes at a time and re-veils everything when safe mode is switched on again. The text is in
  the page all along — nothing is withheld from the browser, and nothing about it is enforced
  server-side. **The one exception is MCP** (point 29): there the flag is enforced, and a
  private project's contents never reach Claude.
  `waiting_for_project_id` (with `waiting_for_note`, the milestone) puts the project on hold
  until something in another project is reached — see point 23. `session_deadline` is the
  project's deadline, `session_deadline_time` an optional hour on it, and
  `session_deadline_day_before` whether the next session has to come a day before it rather than
  on the day at the latest — see point 24. `is_problematic` flags every session still to come red with a "!" — see point 25.
  `sessions_per_week` (a float above 0 up to 7, default 1 — 0.25 is one session every four
  weeks) is the fewest sessions a week it should get — see point 18.
  `is_new_plan_mode` turns every plan section but the last into a mini-project — see point 30.
  `is_matter` makes the row a **matter** rather than a project (point 32): `sessions_needed` is how
  many sessions it takes, `postponed_until` the day before which it asks for nothing, `postpone_count` how many
  times it has been put off (the "Close?" badge), `done_at`
  when it was marked done (marking it done also sets `is_archived`). For a matter `short_goal` is
  "done when" and `long_goal` its plan.
- **ProjectTimeEntry** — a work session for a project (`started_at`/`ended_at`, `description`).
  `project_id` is optional and **has no cascade**: deleting a project orphans the entries instead of deleting them;
  `project_title_snapshot` remembers the project's name ([app/models.py:98-131](../app/models.py#L98-L131)).
- **ProjectTimelineGroup** — a group (column) on the timeline; the `is_backlog` flag = "off timeline".
- **ProjectTimelineItem** — a tile: a project or a note (`item_type` = `"project"`/`"note"`).
- **ProjectDaySlot** — one project booked into one of a day's slots (`slot` = `"A"`/`"B"`/`"C"`).
  `is_done` marks that day's session finished - it lives on the slot, so it clears itself tomorrow.
  `is_failed` is the other way it can end (see point 25); the two are never set together.
  `postponed_count` is how often the session has been pushed onto a later day - a record only;
  it no longer colours anything (see point 18). `mini_project_id` names the mini-project a done
  session counted towards in new plan mode (point 30), None otherwise; `planned_mini_project_id` the
  one it was booked for, None for a session of the whole project.
  Unique on `(user_id, slot_date, slot)`, so a slot never holds two projects. Unlike
  `ProjectTimeEntry` it **does** cascade from `Project`: a slot left by a deleted project is an
  empty booking, not history. The rule "at most one slot a day per project" (as many days as you like) is enforced in
  [app/projects/slots.py](../app/projects/slots.py), not by the schema.

- **DayNote** — one line of notes against one day (`note_date`, `body`, at most
  `DAY_NOTE_MAX_LENGTH` characters). Nothing unique about it: a day takes as many as get written,
  and their order is the order they were written in. It belongs to the user and the date, never to
  a project, so no project deletion cascades it away — see point 16.

- **InboxItem** — one thought captured before it was decided where it belongs: a `body` and
  nothing else. It has no `project_id`, and that absence *is* the state - an item exists precisely
  for as long as no project has been chosen for it. Filing one adds its text to that project's
  `long_goal` as a `- [ ]` to-do and deletes the row in the same transaction, so the inbox is a queue rather than a
  second copy of anything; the × is the other way out, and deletes without filing. Like a DayNote
  it is the user's, never a project's, so no project deletion cascades one away; unlike a DayNote
  it belongs to no date either, because when a thought was had says nothing about where it goes.
  See point 19.

- **Task** — one thing to do: a `title` (at most `TASK_TITLE_MAX_LENGTH` characters), an
  optional `due_date` (a day in `CALENDAR_TIMEZONE`, like a slot's; None means "no date") and
  `is_done`, with `done_at` kept so the Completed list can run newest first. `repeat_rule`
  (one of `REPEAT_RULES` in [app/tasks/routes.py](../app/tasks/routes.py), `weeks:N` for
  every N weeks — 3 to 52, since 1 and 2 are stored as `weekly`/`biweekly` — or None) makes it come
  back when ticked off; `previous_task_id` is set on an occurrence written that way and names
  the one that wrote it — a plain integer, not a foreign key. `slot` (`"A"`/`"B"`/`"C"` or None)
  puts it in one of its day's blocks in place of a session — see point 21. It belongs to the
  user, never to a project, and a day takes as many as get written.

- **MoodRating** — how one day felt: `rating_date` (a day in `CALENDAR_TIMEZONE`) and `score`,
  `MOOD_MIN`…`MOOD_MAX` (1…5). Unique on `(user_id, rating_date)`, so rating a day again rewrites
  its score instead of adding a row. It belongs to the user, never to a project. See point 26.

- **CalendarFeed** — one subscribed iCal URL, plus the last copy of it that was read
  (`cached_ics`) and when. `checked_at` is every attempt, `fetched_at` only the ones that worked:
  the first keeps a dead URL from being retried on every page render, the second is what the page
  means by "last read". Events are not stored — see point 17. `is_grouped` folds each day's
  timed events into one line — the calendar's name and the span from the first start to the last
  end (`_grouped` in `feeds.py`) — for a timetable-like calendar; all-day entries stay separate.
  The folded events are sent along anyway, hidden, for the schedule's "Ungroup calendars" switch
  (point 17).

- **ProjectMiniProject** — one plan section of a project in new plan mode (point 30): its
  `title` and `position` (which tie it to its `# ` heading), an optional `deadline`,
  and `sessions_needed`. Its sessions done are counted from the done bookings credited to it,
  never stored or set by hand. Cascades from `Project`.

The schema in the code matches the latest migration (`20261216_0046`).

## Responsibility boundaries

- **Business logic and database access live inside the `routes.py` functions.** There is no separate service/repository layer.
- **The exceptions are date arithmetic:** time and timezone calculations in
  [app/time_tracking/service.py](../app/time_tracking/service.py), and the two day-keyed modules
  that build on them — [app/projects/slots.py](../app/projects/slots.py) (the A/B/C blocks) and
  [app/projects/day_notes.py](../app/projects/day_notes.py) (the notes under them), both of which
  are shared by the schedule page, the archive and the home page rather than belonging to one view.
- **Talking to anything outside the process** is likewise kept out of the views:
  [app/integrations/feeds.py](../app/integrations/feeds.py) fetches, and
  [app/integrations/ical.py](../app/integrations/ical.py) parses, so
  [app/integrations/routes.py](../app/integrations/routes.py) is forms and flashes like any other
  page.
- **Presentation:** [app/markdown_utils.py](../app/markdown_utils.py) (Markdown→HTML) + Jinja templates.
- **Configuration:** only [config.py](../config.py) reads environment variables.

## Non-obvious things

0. **In Docker the instance directory is `/app/app/instance`, not `/app/instance`.**
   The image puts the repository root at `/app` ([Dockerfile:10](../Dockerfile#L10)), so the
   repo's own `app/instance` sits one level deeper — and that is where
   [config.py:8-13](../config.py#L8-L13) looks for `.env` and the database. The volume in
   [docker-compose.yml](../docker-compose.yml), the entrypoint and `DATABASE_URL` all have to
   name the same path. Until 1.5.0 they did not, and the mounted `.env` was read by nobody.
1. **The database updates itself when the app starts.** Importing `app` runs migrations + possibly table creation
   ([app/__init__.py:47-49](../app/__init__.py#L47-L49)). Disabled by `SKIP_DB_BOOTSTRAP=1` (Docker) so workers don't race.
2. **Two parallel ways of changing the schema.** Besides Alembic migrations, the `initialize_database` function
   ([app/__init__.py:314-484](../app/__init__.py#L314-L484)) adds missing columns with raw `ALTER TABLE`.
   This duplicates migrations — it exists so that old local SQLite files keep working. **Do not extend this block** — make new changes with a migration.
3. **`OPENAI_API_KEY` and the `requests` library are read but unused** ([config.py](../config.py),
   [requirements.txt](../requirements.txt)). The `ai` blueprint they were named after is gone as of 1.5.0;
   the variables stay until the repo owner decides otherwise.
4. **The plan-section "archive" is not a table.** When you archive a project plan section, the text is cut out of `long_goal` and appended to `archived_long_goal`
   via character offsets ([app/projects/routes.py:596-630](../app/projects/routes.py#L596-L630)).
5. **`_get_or_create_timeline` writes to the database during a GET** — it seeds the timeline when
   the user has none ([app/projects/routes.py](../app/projects/routes.py)). It used to exist in two
   copies; removing the `ai` blueprint in 1.5.0 left just this one.
6. **The side menu queries the database on every render** ([app/__init__.py:57-173](../app/__init__.py#L57-L173)) —
   a few queries added to every HTML page; wrapped in `try/except` so it doesn't break the view.
7. **Save on tab close** — `edit_project` recognizes the `_beacon=1` field and responds "silently"
   (204/400/500 without `flash`/redirect, [app/projects/routes.py:150-184](../app/projects/routes.py#L150-L184)).
8. **Time is stored in UTC (naive)**, converted to `CALENDAR_TIMEZONE` only at display time
   ([app/time_tracking/service.py](../app/time_tracking/service.py)). Sensitive — easy to get wrong when changing things.
9. **Demo mode installs nothing when it is off.** `register_demo_mode` ([app/demo.py](../app/demo.py)),
   called once from `create_app`, returns straight after setting `demo_mode = False` in `app.jinja_env.globals`
   unless `DEMO_MODE` is set. Only then does it register the `before_request` hooks (the write
   guard and the hidden pages) and add the `seed-demo` command. It deliberately stays out of
   `inject_feature_flags` — that context processor runs on every render and already queries the database,
   so the flag is a Jinja global instead. Point 5 still applies in demo mode: the guard only stops writes
   on `POST`/`PUT`/`PATCH`/`DELETE`, so the timeline still seeds itself on a GET. The demo shows
   matters only: the templates leave out projects, tasks, the inbox, the tags and the switcher when `demo_mode`
   is on, `DEMO_HIDDEN_ENDPOINTS` leads their pages to the Matters tab, and `seed-demo` creates none.
   The sample data is dated relative to the day it was seeded, so the first page a signed-in visitor
   opens on a new day (in `CALENDAR_TIMEZONE`) leads to `/demo/refresh`, a waiting page
   ([demo_refresh.html](../app/templates/demo_refresh.html)) that posts to the same address, has the
   account seeded again and then opens the page asked for. The date of the data is the demo account's
   `created_at`. The account keeps its id and session token, so nobody else is signed out, and the
   first of several simultaneous requests does the work. If it fails, that visitor sees the old data for the day.

10. **A day off moves the bookings newest first.** `shift_bookings_forward`
    ([app/projects/slots.py](../app/projects/slots.py)) pushes every booking from the chosen day
    on one day later, so each one lands on the date the booking after it has just left. Walking
    the rows the other way round would hit the unique constraint on `(user, date, slot)` halfway
    through, and so would moving them all in one flush — hence the `flush()` per row. Two
    consequences: **a booking already marked done does not move at all** — it happened, and "done"
    belongs to a date, so moving it would file the work under a day it was not done on and quietly
    undo it (a block with one in its way is held back too, having nowhere to land) — and the shift
    can push a booking past the edge of the schedule page, which is why that page's window grows to
    the last booked day (`weeks_to_cover`) instead of being a fixed three weeks.

    The day's **notes travel with it**, in `shift_notes_forward`
    ([app/projects/day_notes.py](../app/projects/day_notes.py)), called by the same endpoint. That
    one is a plain date change: a note has no "done" to stay behind for and no slot to collide
    over, so nothing holds one back and nothing needs flushing row by row.

11. **A tag is not stored anywhere.** `#shop` in "- [ ] call the printer #shop" is text in
    `Project.long_goal` and nothing else — no table, no column, nothing to keep in step. The tag
    tag page (`/projects/tags`, linked from the home page) carries no tags of its own: it arrives
    with a spinner in the HTML and asks `/projects/tags/search`, which reads every active plan and
    groups what it finds (`_collect_tags` in [app/projects/routes.py](../app/projects/routes.py)). Three rules follow the same `TAG_PATTERN`
    ([app/markdown_utils.py](../app/markdown_utils.py)) so the views cannot disagree: a tag starts
    with a letter, may not follow a word character or "(" (so `C#` and a `](#anchor)` link target
    are not tags), and **only counts inside a list item** — which is why the block editor paints
    them in list blocks alone. The JavaScript copies of the pattern
    ([plan-block-editor.js](../app/static/js/plan-block-editor.js),
    [tag-list.js](../app/static/js/tag-list.js)) spell it with Unicode property escapes, because
    JavaScript's `\w` is ASCII and would cut `#dom-i-ogród` short.

12. **The home page's health score is a convention, not a measurement.** `system_health`
    ([app/projects/slots.py](../app/projects/slots.py)) is one ratio — how many of the sessions
    booked over the 7 days **before today** were marked done (A, B and C alike; an unfilled slot
    counts on neither side of it) — with the bands at 75 and 50 deciding the colour. The window and
    those two numbers are constants at the top of the file; change them there, not in the template.
    Two consequences worth knowing: today is deliberately outside the window, so the score moves in
    the morning only when yesterday was left unfinished, and a week with nothing booked scores zero
    rather than dividing by zero.

    **Planning is not scored.** It used to be 40% of the number, which was wrong twice over: having
    booked ahead is the baseline rather than an achievement, and because it is normally complete it
    put a permanent floor under the score that no amount of missed sessions could break through. It
    shows as the "Not scheduled" list on the same page instead. App settings can switch that
    widget off (`User.is_not_scheduled_hidden`, `POST /settings/not-scheduled`); it is on the
    account rather than in localStorage like the rest of that window, so that Claude reaches it
    too: get_today's `is_not_scheduled_hidden` and `update_settings` over MCP.

    **The week behind the score is drawn on request.** `health_history` works out the score as it
    stood on each of the last 15 days (`HEALTH_HISTORY_DAYS`) - each one over the 7 days before it,
    exactly like today's - from one grouped query, and `GET /health/history`
    ([app/main/routes.py](../app/main/routes.py)) returns it. The widget's **Show** fetches it and
    [health-history.js](../app/static/js/health-history.js) draws the line with a spinner in the
    meantime, the way the Statistics card on a project page works: the home page itself never pays
    for it. It reads the bookings as they are now, so a session ticked off late raises the past
    points too.

13. **The API answers a click, the web page answers a form — so their `start` rules differ.**
    `POST /time-tracking/projects/<id>/start` refuses with a 409 while another project's timer
    runs, because the web page has room to say so and a Stop button to press. The menu bar has
    neither: one click means "this is what I am on now", so `POST /api/v1/timer/start`
    ([app/api/routes.py](../app/api/routes.py)) stops whatever was running and reports it back as
    `stopped`. Two rules on purpose, not an oversight — keep them apart.
14. **`/api/v1` is unreachable with a cookie, and the pages are unreachable with a token.**
    The API uses `_token_required` rather than `@login_required`, which would redirect a desktop
    client to an HTML login page it can only read as a confusing 200. Nothing in `app/api/`
    touches `current_user`; the authenticated user is put on `g.api_user` instead.
15. **Archiving a project is about planning, not about hiding it.** `is_archived` takes the
    project out of every surface that exists to *fill a block* — the "Not scheduled" list and the
    health count on the home page, the picker behind an empty block on the schedule, the timeline,
    the tag search, the project switcher — and `assign_slot`
    ([app/projects/slots.py](../app/projects/slots.py)) refuses it a slot outright, which is why the
    project page drops its "Plan next session" button rather than opening a dialog that can only say
    no. What it deliberately does **not** do is touch `project_day_slots`: a session already booked
    still stands, still shows on the schedule board and the home page, can still be moved, freed or
    ticked off, and still counts towards the health score. That is the whole point — you archive
    something you have stopped taking on, not something you have stopped doing this week.

    One exception follows from it, in `build_project_switcher_context`
    ([app/__init__.py](../app/__init__.py)): an archived project **sitting in a slot today** is back
    in ⌘K, under "Today" and tagged `archived`. It is today's work, so it has to be reachable; it
    still stays out of the list of everything else underneath. The switcher reads today's slots
    first for exactly this reason — which projects to make an exception for is read off them — and
    is still two queries.

16. **A day sheet's notes are live in the archive, and the blocks above them are not.** The same
    macro draws both pages ([app/templates/projects/_day_sheet.html](../app/templates/projects/_day_sheet.html));
    `readonly=True` drops every control that would change a booking, because nothing about a day
    that has been can still be planned. It deliberately leaves two things alone: the ✓ on a booked
    block, and the note list under it. Both describe what a day *was* rather than what is planned
    for it, and both are usually filled in afterwards — so `add_day_note` takes any date without
    asking where it falls, and one script
    ([app/static/js/day-notes.js](../app/static/js/day-notes.js)) serves the board and the archive.
    A note is also the one thing on a sheet that outlives the project it was written about: it has
    no `project_id`, so deleting a project takes its bookings and leaves the notes.

    **The home page is the third place that list appears.** Today's lines — the events off the
    subscribed calendars, then the notes written by hand — are rendered in a box under today's
    three slot cards by the same `day_notes` macro, off the same two calls the board makes, asked
    for one day instead of a month. It is markup parity rather than a second implementation: the home page carries
    `[data-day-lines]`, which day-notes.js takes as a root alongside the board and the archive, and
    `[data-day-notes]`, which the calendar refresh below already patches by date. Only the spacing
    differs, through the macro's `extra_class` — there is no sheet there for the list to be the
    foot of. The + comes with it, so today can be noted from the page the day is read on.

    The line itself is the control that rewrites it — a `<button>` styled back down to plain text,
    swapped for an input in place. Enter and clicking away keep what was typed; **Escape puts the
    line back, and an emptied line is left as it was**, because clearing the text by accident is
    not the same gesture as reaching for the ×, and only one of the two is meant to lose it.

17. **A subscribed calendar is cached whole and expanded per page.** There is no such thing as
    asking an iCal URL for a date range — the file is the whole calendar or nothing — so
    `fetch_feed` takes all of it (capped at `MAX_FEED_BYTES`) and `CalendarFeed.cached_ics` holds
    it exactly as it arrived. `events_by_day` ([app/integrations/ical.py](../app/integrations/ical.py))
    then works out the occurrences **for the days the page is showing**, every time it renders: the
    download is everything, the expansion is the window. Storing events instead would mean deciding
    how far ahead to expand a weekly meeting that repeats forever, and re-deciding it whenever the
    window grew; parsing a few hundred lines is cheaper than that, and it means a feed that stops
    answering keeps showing the calendar it last knew about instead of emptying the sheets.

    Each line carries `ends_at` (`_ends_at` in [feeds.py](../app/integrations/feeds.py)): when it
    is over on that day, or the following midnight for an all-day entry. `calendar-feeds.js`
    strikes out the lines whose end has passed, by the server's clock in the calendars' timezone
    (`data-calendar-now`, rendered by the `calendar_now` template global) rather than the
    browser's, and re-checks every minute.

    A grouped calendar's day comes out as its one line (`group_role` "line") **and** the timed
    events folded into it (`group_role` "part"), rendered as `data-group-role` on the `<li>`. The
    stylesheet hides the parts everywhere; on the schedule page, "Ungroup calendars" (shown only
    when `has_grouped_feeds` finds a switched-on grouped calendar) swaps the two by setting
    `data-ungroup-calendars="on"` on `<html>`. It is not saved anywhere: it lives in a variable
    in `base.html` for as long as the page does, so a reload, another page, or a back/forward
    restore from the bfcache (`pageshow` with `persisted`) brings the schedule back grouped. Swapping is CSS only — no request, and the weeks the calendar
    view loads as it scrolls and the lines the refresh redraws carry both versions already.

    **The expansion is cached per version of the calendar** (`_expanded` in
    [feeds.py](../app/integrations/feeds.py)), keyed on the feed, its `fetched_at`, the window and
    the timezone, and bounded at `MAX_CACHED_WINDOWS`. Without it the same text was re-parsed on
    every render, which is most of what a schedule page costs once there are calendars on it:

    | calendars (407 events each) | render, uncached | render, cached |
    |---|---|---|
    | none | 3.6 ms | 3.6 ms |
    | 1 | 12.5 ms | 4.0 ms |
    | 3 | 30.5 ms | 4.5 ms |
    | 10 (the maximum) | 93.6 ms | 6.6 ms |

    A re-read changes `fetched_at`, so the first render after one pays the ~90 ms again and the
    rest come off the cache — and that first one is the background refresh request, not a page
    anybody is waiting on. Nothing is invalidated by hand; old keys age out.

    Inside that, a recurring event is **walked from its own DTSTART**, not from the window: `COUNT`
    is an ordinal, and an occurrence is only the fifth if the four before it were worked out too.
    Everything before the window is counted and dropped. The two limits that bound the walk are
    therefore different numbers and must stay that way — `MAX_OCCURRENCES` is how many occurrences
    a page may be handed, `MAX_STEPS` is how far the walk may travel to reach them. Conflating them
    is a real bug this code has already had: a daily meeting standing since 2019 is 2,800 rounds
    from this week, the walk stopped at 2,000, and the event silently vanished from every sheet.

    **Nothing is fetched while a page renders.** There is no scheduler in this app, so a page
    being looked at is still what drives the reading — the schedule, and now the home page, which
    shows the same lines for the one day it is about — but it does it *after* it is on the screen,
    not in the render someone is waiting on. The render asks `has_stale_feeds` (one count, no
    network) and, if anything is due, carries `[data-calendar-refresh]` with the days it is
    showing; [calendar-feeds.js](../app/static/js/calendar-feeds.js) then posts to
    `/integrations/calendars/refresh-due`, which runs `refresh_due` and answers with the events
    for those days, and the page patches in whatever came back different. A stale calendar on a
    host that takes three seconds to answer costs a 13 ms render and a request nobody is watching,
    where doing it inline cost three seconds of blank screen.

    While that round runs, the page shows a spinner in its top right — not a request for
    patience, since the page is already complete, but the honest statement that the event lines
    may still change underneath. It is the only thing the reader sees of any of this.

    The safeguards behind that are still worth keeping: a feed is only re-read once the user's own
    `calendar_refresh_minutes` have passed, a failed read counts as a read for that purpose (so a
    dead URL is retried on that interval rather than on every page), and a round is bounded by
    `REFRESH_BUDGET_SECONDS`, with whatever is left over staying due for next time. The two
    fetches that *are* synchronous are both ones a person asked for and is watching: adding a
    calendar, and "Read them now".

    With JavaScript off, a calendar is read when it is added and when that button is pressed, and
    not otherwise. That is the trade: the alternative was every reader occasionally paying for it.

    The URL is fetched by the server, so `add_feed` refuses one whose host resolves to a private
    or loopback address: registration can be open, and without that check the app would be an
    open proxy into whatever network it is deployed in.

18. **A session goes red when its project falls behind, not when it is moved.** Each project has
    `sessions_per_week` (default 1, in the project's settings): any number above 0 up to 7, so a
    fraction is a slower rhythm — 0.5 is one session every two weeks, 0.25 one every four — and
    the tooltip says it that way ("1 session every 4 weeks", `sessions_per_week_label`).
    `allowed_gap_days()` turns it into the longest a session may come after the one before:
    7 / sessions a week, a float, so twice a week allows 3.5 days and 0.25 a week 28. `warn_level()` in [app/projects/slots.py](../app/projects/slots.py)
    gives an open session (not done, not failed) a red tint and one "!" when its project is
    problematic (point 25) or when `is_behind_frequency()` says it comes more than that many days
    after `previous_session()`. A done or failed session is never flagged; `warn_title()` is the
    tooltip ("Below 1 session a week — 8 days after the session before (30 Oct)").

    The session before is the latest booking of the project before this one's day that counts as
    a session: a done one, or one still to come (today or later, not failed) — a session planned
    for today is what next week's is measured from. A past one never ticked off does not count; as
    far as the app knows it did not happen. A project with none is measured from the day it was
    created, so a new project's first session is held to the same rhythm. A page never reads the
    history itself: it names the days it shows (`prime_session_window`, called by the schedule,
    its scrolled-in weeks, the archive and the home page), and on the first block that asks
    (`_load_window`, kept on `g`) two small queries fetch, per project, the one latest counted
    day before those days — newest first down the `(project_id, slot_date)` index, stopping at
    the first that counts, a row or two per project — and the counted days inside them. A block
    is then measured from the latest of its project's days before its own (a binary search,
    `_latest_before`) or that one day before the window. The cost does not grow with the years
    of sessions behind it, and weeks with no sessions cost no query. A caller that did not
    prime still gets the right answer from a direct query (`_counted_day_before`).

    Moving a session is therefore free until it crosses the line. The board applies a move before
    the server answers, so [schedule-board.js](../app/static/js/schedule-board.js) works the same
    rule out itself (`warnFor` / `previousSession`): each block's content carries the project's
    allowed gap (`data-session-gap`), its sessions a week (for the tooltip) and its last session
    before today (`data-session-before`, with `data-session-before-creation` when that is the
    creation day), and the script adds the project's other sessions it can see on the board, all of
    which are today or later. A move can change what the project's other session is measured from,
    so after one the moved blocks and every block of the projects in it are redrawn
    (`refreshBlocks`), with the board's sessions indexed by project once per pass — never a
    search of the whole board per block, which with a year of weeks scrolled in would grow with
    the square of the board.

    `postponed_count` on `ProjectDaySlot` is still kept by `move_booking` and
    `shift_bookings_forward` (`postponement_after`: a later day is one step on, an earlier one a
    step back), but only as a record: it no longer colours or marks anything.

    The tint is backed by a **`!`** between the title and the block's buttons, because a colour on
    its own is not something every reader can tell apart; it takes the block's own accent rather
    than a third colour, and it carries the tooltip. It is not rendered on a finished session — the
    block is green by then and nothing about it is late. Being a sibling of the content rather than
    part of it, it does **not** travel on a move, so `refreshCell` redraws it and `moveContentInto`
    anchors on the letter instead of on the `×`: inserting before the `×` would drop the content
    behind a `!` the block has not shed yet.

19. **The inbox is a queue between two moments, not a list of anything.** Capturing and filing
    are different jobs done in different states of mind: on a phone you have a sentence and no
    patience for picking a project, at the desk you have the list in front of you and the choice
    is obvious. So an item arrives with nothing but its text and waits on the home page until a
    project is chosen. Nothing about it is stored anywhere else, and it stops existing the moment
    it is filed or thrown away.

    **Capture is two doors into one endpoint.** `manifest.webmanifest` declares a `shortcuts`
    entry, which Android puts in the menu behind a long press on the installed app's icon; it
    opens `/inbox/capture`, a page holding a textarea and a button and nothing else. The + on
    the home page's Inbox widget opens the same box in place, and both post to `POST /inbox`, which
    also takes a form body so a shortcut app or curl can reach it. The shortcut earns its keep by
    landing on the field instead of on the home page: the thought goes down before today's plan
    is on screen to argue with it, and the keyboard that comes up has a mic on it.

    The capture page focuses its box with `autofocus`, but **whether the soft keyboard opens is
    the browser's decision** - Chrome on Android usually waits for a tap - so that is a head
    start rather than a guarantee, and the box is sized to be an easy target either way. A save
    leaves the text in the field if it failed and the focus in the field if it worked, because
    the field holds the only copy and a second thought should not need a second trip through the
    launcher.

    Filing is the ordinary half: the picker on the home page posts to `/inbox/<id>/file`, which
    adds the text to `Project.long_goal` as a `- [ ]` to-do and deletes the row in one
    transaction (`add_loose_todo`). The to-do goes loose above the first `# ` section, after
    whatever is already loose there, or at the end of a plan with no sections, so the first
    section - whose title the schedule, the timer and the API read - is left as it was. The text is
    folded onto one line, since a newline would end the item and a `# ` line would start a section. The
    widget is there even when the inbox is empty: the + on it has to be able
    to fill it without a reload, and the row markup and project list it clones come from the
    `<template>` that section carries.

    **The × deletes without filing, and an item that has already gone counts as deleted.** Both
    the × and the picker take the row off the page before the request goes out and put it back
    where it was if the answer says no, so answering a second click with an error would only
    produce a failure the page then has to undo - and "it is not in the inbox" is what the caller
    asked for either way. That is the rule `delete_note` follows for a day note, for the same
    reason. Nothing is confirmed first: an item that should not have been captured is not worth a
    dialog, and that is the trade for making capture as careless as it is.

20. **The Statistics card counts on request, and a "session" there is a day, not a booking.**
    A project page carries no figures of its own until somebody presses Show. Working them out
    means reading every booking and every timer entry of the last three weeks
    (`project_statistics` in [app/projects/slots.py](../app/projects/slots.py), through
    `tracked_seconds_by_day` in [app/time_tracking/service.py](../app/time_tracking/service.py)),
    and a project page is opened far more often than the numbers are wanted - so the card arrives
    empty, [app/static/js/project-statistics.js](../app/static/js/project-statistics.js) asks
    `GET /projects/<id>/statistics` for them, and the page costs nothing until it is asked.
    Pressing it again re-reads rather than showing what came back before: a session ticked off in
    another tab, or the clock stopped a minute ago, belongs in the answer.

    Nothing is stored. There is no statistics table and no column anywhere - the figures are
    counted from the bookings and the entries every time, which is the same bargain the tag page
    makes (point 11) and for the same reason: a number kept in step with two other tables is a
    number that will eventually disagree with them.

    A **session** is a *day this project was worked on* - a booking ticked done, or time on the
    clock, or both, counted once. Neither half is enough on its own: counting only the ticked
    bookings scores a zero for someone who works from the timer and never marks the block done,
    and counting only the tracked time loses the sessions done away from the keyboard. The time
    per session comes from the timer alone, since a booking says nothing about how long it took,
    so a session that was never timed averages in as zero - which is what "average time spent on
    a session" has to mean when some of them were not timed at all.

    The window is three weeks **ending today**, unlike the health score (point 12), which ends
    yesterday. Nothing here is a score that can fall, so there is no morning drop to avoid, and
    the session just finished belongs in the figures.

    This replaced two fields in 1.8.0: a project's `frequency` (a sentence about how often to
    come back to it) and `daily_target_minutes` (minutes to aim for, which the home page read as
    a percentage). Both were intentions typed once and never checked against anything; both
    columns were dropped in migration `20260917_0027`.

21. **A task is the same row everywhere, and moving it is the edit that matters.** The Tasks
    page, every sheet on the schedule and in the archive, and the box on the home page render
    the same markup (`task_row` in [templates/tasks/_tasks.html](../app/templates/tasks/_tasks.html),
    mirrored by `buildTask` in [tasks.js](../app/static/js/tasks.js) — change both together),
    and one script drives all of them through three endpoints: `POST /tasks`,
    `POST /tasks/<id>/update` (any of `title`, `due_date`, `is_done`; an empty `due_date` takes
    the date away, an empty title is refused rather than read as a delete) and
    `POST /tasks/<id>/delete` (already gone counts as deleted, as for a day note).

    Every change is applied to the page first and undone if the server says no. Where a moved
    task lands depends on the page: the Tasks page arrives with its tasks as JSON and redraws its
    groups from them, while a page of day lists looks for `[data-task-list][data-date=…]` of the
    new day and drops the row from the old one — so a task moved past the edge of the schedule
    simply leaves it, and the status line says where it went. The home page's list carries
    `data-accepts-overdue`, because it shows today's tasks *and* every open one whose day has
    gone (`overdue_tasks`); the schedule starts at today, so without that box an overdue task
    would only be on the Tasks page.

    The quick moves in the ⋯ menu are counted in the browser from `data-tasks-today`, which the
    server renders from `today_local()` — the browser's own clock could be in another timezone
    from the one a task's day is kept in. "This weekend" is the coming Saturday, or the next one
    when it already is the weekend; "Next week" is the coming Monday. A right click (or a long
    press) on a row opens the same menu where the pointer is, and the row it is changing is
    outlined in the primary colour while it is open.

    A day off moves the open tasks from that day on, with the bookings and the notes
    (`shift_tasks_forward`); a finished task stays on its day, for the reason a finished session
    does (point 10).

    **A repeating task is one open row, not a series.** Nothing about the occurrences ahead is
    stored: ticking one off (`is_done` → true on a task with a `repeat_rule`) keeps that row as
    the done record and writes the next one, with the same title and rule, on the date
    `next_due` gives — and only then. So a daily task shows on one sheet, not on every sheet of
    the month, and editing or moving the open occurrence never has to ask "this one or all of
    them". The update answers with the new row as `next`, and the page places it like a moved
    task.

    `next_due` counts from the occurrence's own date, so a Monday task stays on Mondays however
    late in the week it is ticked off, but always lands **after today**: a daily task neglected
    for a week comes back tomorrow, not as seven overdue copies. Months are counted from the
    occurrence each time (`_add_months(start, n)`), so the 31st skipped past a short month lands
    on the 31st again; across occurrences a task on the 31st does drift to the 30th after a
    30-day month, because only the last date is kept — storing an anchor day would fix it if it
    ever matters.

    **Reopening takes the written occurrence back** (`removed_id` in the answer), unless it has
    been done itself in the meantime — then it is a record of its own. `previous_task_id` is
    what links the two, and it guards the other direction too: a task that has already written
    a finished occurrence writes no new one when re-ticked, so ticking an old record in
    Completed cannot start a second series. Deleting a task clears `previous_task_id` on the
    occurrence it wrote, because SQLite may give the deleted id to the next task added.

    The rule labels exist twice — `REPEAT_RULES` on the server, `REPEAT_LABELS` in
    [tasks.js](../app/static/js/tasks.js) — change both together.

    **A task can take a block in place of a session.** The menu's **Block** item opens a page of
    its own, as Repeat does (`showBlockChoices` in tasks.js): None, A, B or C of its day (of today, for a task with no day or an overdue one — the same
    request moves it there), with the current one ticked and a taken one greyed out; `Task.slot` holds
    the letter. A block holds one thing, but bookings and tasks are two tables, so the unique
    constraint on `project_day_slots` cannot say so: `slot_task` / `block_taken_by` in
    [slots.py](../app/projects/slots.py) do, and every way of filling a block asks them —
    `assign_slot` and `move_booking` refuse a block holding a task, the planner shows it as
    taken, and `update_task` refuses a block holding a session or another task (409). The
    schedule, the archive and the home page draw such a task **inside the block**, with the
    usual task row, and leave it out of the day's list; the board neither moves it nor drops
    anything on it (`holdsTask` in [schedule-board.js](../app/static/js/schedule-board.js)).
    Elsewhere the row carries the letter as a small badge.

    It follows the task: moved to another day it keeps the letter if that block is free
    there and goes into the day's list if not (or with no day, or a day already gone); a
    repeating one's next occurrence comes back in the same block when it is free on its
    day; a day off moves an open one with the bookings and drops the letter only if what
    is in its way stayed put, and a finished one stays and holds its block like a finished
    session (`shift_bookings_forward` counts it as staying). It is not a session: it counts
    nowhere in the health score, the statistics or the API's slots. Any change that puts a
    task into a block or takes one out reloads a page that draws blocks — redrawing a block
    is the template's job — and the status line carries the message across the reload.

    **Tasks can also arrive in bulk, from CSV**, on the Integrations page
    (`POST /integrations/tasks/import`, a file or pasted text). Columns are `title`, `due_date`,
    `done`, `repeat` — by header name if the first row names them (Polish names too), otherwise in
    that order; commas, semicolons and tabs are sniffed, and dates may be ISO or `dd.mm.yyyy`.
    It is **all or nothing**: `parse_tasks_csv` reads every row first and a single unreadable one
    imports none of them, so sending a corrected file again cannot leave the good half in twice.
    Capped at `CSV_MAX_ROWS` rows and `CSV_MAX_BYTES`.

22. **The schedule has two views, and the server renders neither of them.** "Calendar" (the
    default) and "Sheets" are the same markup — the week sections in
    [_schedule_weeks.html](../app/templates/projects/_schedule_weeks.html), each day the
    `day_sheet` macro — laid out two ways by the stylesheet, keyed on `data-schedule-view` on
    `<html>`. The choice lives in localStorage (`app-schedule-view`) and is applied before first
    paint, like the theme, and switched from App settings without a reload. Because the markup is
    one, every script on the board works in both without knowing which is on.

    The calendar view is a row of seven columns per week (Monday first, this week's past days
    left as hatched placeholders), each day split into sessions, events & notes, and tasks — the
    part heads are CSS `::before` content, so the sheets view and the archive never see them.
    Under 1200px it becomes an agenda, one row per day. It opens on the same number of weeks as
    the sheets view; its "Show more weeks" adds two more in place instead of reloading the page
    ([schedule-calendar.js](../app/static/js/schedule-calendar.js) →
    `GET /projects/schedule/weeks?from=<Monday>`, which answers the same week sections as HTML in
    JSON), up to `MAX_SCROLL_WEEKS` ahead. The scripts bind to the page rather than to a sheet,
    which is what lets the appended weeks work as they arrive. The calendar refresh
    (point 17) still covers only the weeks the page opened with; a week loaded later shows the
    cached copy.

23. **Waiting is a pause in the planning, nothing more.** A project can be set (⋯ → "Waiting
    for…") to wait for a milestone of one other project: `waiting_for_project_id` names the
    project, `waiting_for_note` the milestone, as free text — it is usually a heading or a line
    of the other plan, but nothing ties it to one, so rewriting that plan cannot break the link.
    The dialog **suggests** those lines: picking a project asks `GET /projects/<id>/milestones`
    (`_plan_milestones` — its headings and open items, ticked ones left out) and
    [waiting-for.js](../app/static/js/waiting-for.js) lists them under the field, filtered as you
    type. A pick only types the line into the field; the text is what gets saved. They are fetched
    rather than rendered into the page because they are another project's plan, and a private
    one's are left out while safe mode is on.
    What it changes is the home page's "Not scheduled" list (`unscheduled_projects` in
    [app/projects/slots.py](../app/projects/slots.py)), and the picker behind an empty block
    (`slot_candidates`): there is no next session to plan for a project until what it waits for
    has happened. Unlike archiving (point 15) it does not take the project off the timeline or
    the switcher, and `assign_slot` still books it — "Plan next session" on its own page still
    works, since a waiting project can still have work worth a session.

    **One project at most, and never round in a circle.** A single column rather than a table
    keeps the links a forest: every project has at most one parent. `set_waiting_for`
    ([app/projects/routes.py](../app/projects/routes.py)) refuses a target that already waits on
    this project down any chain (`_waits_on`), and the dialog leaves those out in the first place
    (`_waiting_for_choices`), so two projects can never end up waiting for each other. SQLite does
    not enforce the key, so `delete_project` lets go of the projects that were waiting for the
    one being deleted.

    Both ends say so on the project page: the waiting project gets an amber strip like the
    archived one, with Change and Stop waiting, and the project it waits for gets a neutral strip
    naming each project held up by it, with **Milestone reached** — which is the same
    `clear_waiting_for`, posted from the other side with `next_project_id` to come back to.

    The **Projects** page has two tabs as two URLs — the timeline, and `?view=waiting`, which is
    the forest drawn as a diagram. `_waiting_diagram` lays it out on the server: projects waiting
    for nothing in the first column, each step of waiting one column right, a leaf on the next
    free row and a parent centred on its children. The cards are all one size, so the template
    only places what it is given and draws the arrows as one SVG underneath; nothing measures
    anything in the browser. Archived projects stay in the diagram (dashed arrow): a project still
    waiting for an archived one is exactly what the page is there to show. The milestone of a
    private project is covered in safe mode, like its plan.

24. **A session deadline asks, it never refuses.** `session_deadline` on `Project` (⋯ →
    "Session deadline…" on the project page, `set_session_deadline` / `clear_session_deadline`)
    is the project's deadline, and `session_deadline_day_before` says how long before it the
    next session has to happen: off ("On the deadline day at the latest", the default and how
    every deadline set before the choice existed reads), the deadline day is still in time; on
    ("At least a day before", the select in the dialog), the day before is the last one.
    `last_session_day()` turns the two into one day, and everything that decides lateness —
    `is_after_deadline()` on the server, `data-deadline-last` on the board — compares against
    that day, never the deadline itself. With "a day before", the deadline has to be tomorrow
    or later. It belongs to the project rather than to a booking because it is set before anything is
    booked. Booking or moving a session past it pops up a `confirm()` **before** anything is
    sent — the planner dialog (`confirmLate` in
    [day-planner.js](../app/static/js/day-planner.js), on `after_deadline` per day and on the
    picker's `deadline_warning`) and the board (`lateQuestion` in
    [schedule-board.js](../app/static/js/schedule-board.js), weighing both sessions of a swap)
    — so a "no" leaves nothing to undo, and a "yes" books it. The planner also marks the late
    days in red and the picker says "Past its deadline" under a project before anything is
    clicked. The server applies the same rule on its own and answers `assign_project_slot` and
    `move_project_slot` with a `warning` beside the `message` (`deadline_warning` /
    `move_deadline_warning` in [app/projects/slots.py](../app/projects/slots.py)), for a client
    that did not ask first; the pages ignore it, having already asked. A day off cannot ask
    block by block, so it books first and `alert()`s the projects it has just pushed past
    their deadline. Setting a deadline that a session already booked overshoots flashes a
    warning.

    **Ticking a session done clears the deadline only once its day has gone by**
    (`meet_deadline` → `clear_past_deadline`, called from `set_session_done`, `set_block_done`
    and a group member ticked off); a deadline still to come stays, since a project booked on
    several days is rarely done with the first of them. Reopening the session does not bring a
    cleared one back.

    On the schedule and the home page a booked block still to be done prints the deadline's day
    of the month ("14") on end in place of its A/B/C letter, with the full date in the tooltip,
    in red when the block's own day is past it.
    The date rides on `[data-slot-content]` (`data-deadline`, `data-deadline-label`) like the
    frequency data, because it belongs to the project and the letter belongs to the
    position: `setLetter` in [schedule-board.js](../app/static/js/schedule-board.js) rewrites
    the letter after every move, and puts the plain letter back (`data-slot-letter`) when the
    block is freed or holds a finished session.

    The deadline can carry an hour (`session_deadline_time`, the optional second field in the
    dialog). The slots have no clock time, so being late is still decided by the day alone; the
    hour is printed beside the day as a second, smaller column ("17 14:30"), rides on the
    content as `data-deadline-time`, and is part of `project_deadline_label()` wherever the
    deadline is named in words. Clearing or meeting the deadline clears the hour with it, and
    the "day before" choice too. A deadline wanting its session a day early is named as
    "14 Oct, session at least a day before", since every place that names it is also saying why
    a day counts as late; the project page's badge leads with the day to plan for instead
    ("Session by 13 Oct · deadline 14 Oct").

    The schedule marks every day a deadline falls on (the deadline day, not the last session
    day) with a purple **D** in the sheet's header (`deadlines_by_day`, archived projects left
    out). Its list of projects — each with its hour and "session at least a day before" where
    they apply — is rendered into a `<template>` beside it and shown by
    [deadline-days.js](../app/static/js/deadline-days.js) in one panel fixed to the viewport,
    since a sheet clips anything that sticks out of it. The clicks are caught on the document,
    so the weeks the calendar view loads as it scrolls get a working D unbound. The archive
    renders no D: its days are past.

25. **A failed session makes its project problematic.** The ⋯ menu on the project page offers
    "Mark session failed" beside the "Mark done" button whenever the project has a session today
    (`toggle_session_failed` → `set_session_failed` in
    [app/projects/slots.py](../app/projects/slots.py)). It sets `is_failed` on the booking (and
    clears `is_done`) and `is_problematic` on the project, which then gets a red banner on its
    page. While a project is problematic **every one of its open sessions is red with a "!"**,
    whatever its sessions a week — `warn_level()` asks about the project first and the frequency
    second, and the board's `warnFor` mirrors it from `data-problematic`. The home page's cards
    carry the same mark and tint, from either cause.
    **Any session of the project ticked done clears the flag** (`meet_deadline`, alongside the
    deadline); taking the failure back does not. The flag can also be switched by hand in the
    project's settings (`is_problematic` through `edit_project`). A failed session has ended:
    it shows ✗ / "Failed", carries no marks, keeps its place on a day off like a done one, and
    loses the mark when it is moved onto another day.

    **Ending today's session asks for the next one.** Marking it done or failed on the project
    page goes through only when the project already has a session booked after today, or the
    request says `skip_next` — leaving it unplanned on purpose. Otherwise `toggle_session_done` /
    `toggle_session_failed` answer 409 with `needs_next_session` (`_needs_next_session` in
    [app/projects/routes.py](../app/projects/routes.py)), and the page
    ([day-planner.js](../app/static/js/day-planner.js), `endSession`) asks: "Plan next session"
    opens the planner and, once a block is taken there, sends the done/failed itself and reloads;
    "Skip planning" sends it again with `skip_next`; Cancel leaves the session as it was.
    Reopening a session or taking a failure back needs nothing. The project page's plan button
    says which state the project is in (`_next_session_label`): green with the next session's
    day and block ("Next: Thu 6 Nov · A"), amber with "Not planned" while there is none after
    today - today's own session is the one being worked on, not the next.

26. **Mood is rated once a day and read as a week.** The button left of **+ Matter** on the home
    page opens a dialog of five numbers; picking one posts it to `POST /mood`
    ([app/mood/routes.py](../app/mood/routes.py)) and closes the dialog, and
    [mood.js](../app/static/js/mood.js) redraws the button and the ring from the answer. The day
    has one `MoodRating`, so pressing the button again later opens on the score already given and
    picking another rewrites it. The System health widget shows the average over the last 7 days
    (`MOOD_WINDOW_DAYS`) as a second ring — **ending today**, unlike the sessions score (point 12):
    a mood rated this morning is already what the day felt like. Days nobody rated are left out
    of the average rather than counted as anything. The ring is always the primary colour, not a
    band's, because that colour is what tells the mood line apart on the chart.
    `GET /health/history` adds the mood average as it stood on each of the 15 days (`mood`,
    `mood_days`, `mood_score`; `mood` is None for a week with nothing rated, and the line breaks
    there). The chart lays the 1–5 scale over the 0–100 one so that 1, 3, 4 and 5 fall on the
    0, 50, 75 and 100 lines — one set of gridlines reads for both, with the mood scale on the
    right-hand axis — and today's value of each line sits in the legend instead of on the plot.

## What not to touch (and why)

- **The raw `ALTER TABLE` in `initialize_database`** ([app/__init__.py:314-484](../app/__init__.py#L314-L484)) —
  an older backward-compatibility mechanism for local databases. Change the schema with an
  Alembic MIGRATION, not here.
- **The database auto-bootstrap at startup** ([app/__init__.py:47-49](../app/__init__.py#L47-L49)) and the
  `SKIP_DB_BOOTSTRAP` switch — deliberately disabled in Docker so workers don't race.
  Don't change this logic in passing.
- **`OPENAI_API_KEY` and the `requests` package** — present but unused. Don't build assumptions
  on them; don't remove them without confirming with the repo owner.
- **UTC time handling** in [app/time_tracking/service.py](../app/time_tracking/service.py) — dates are stored
  naive as UTC and converted only at display time. Keep this pattern (`ensure_utc`); don't mix
  timezones in the database.

27. **The plan's block editor is fitted to touch screens.** Everything here is switched on by
    `(pointer: coarse)` — a phone or a tablet — and each gesture also checks its own
    `pointerType`, so a mouse or trackpad on the same device keeps the desktop behaviour; on a
    desktop nothing changes. In [plan-block-editor.js](../app/static/js/plan-block-editor.js):

    - **A tap anywhere in a line's own box starts editing it** (`_focusFromTap`): an iPad only
      placed the caret on a tap that hit the letters. The box is the line's full width and the
      gap above it; for a touch tap there the editor checks whether the line got the caret, and
      if not puts it there itself, at the letter under the finger (`caretRangeFromPoint`) or at
      the end of the line, inside the tap so iOS raises the keyboard. A tap anywhere else — the
      card around the lines, its margins, a bullet or a handle — is left alone and raises no
      keyboard.
    - **Enter and Backspace also go through `beforeinput`** (`_onBeforeInput`):
      on-screen keyboards often send "Unidentified" or no keydown at all, so a line was not
      split or merged. `insertParagraph` (and an `insertLineBreak` that was not Shift+Enter)
      splits, `deleteContentBackward` at the start merges; a key the keydown handler already
      took never gets here.
    - **Dragging across lines to select several is mouse-only**, and every pointer gesture ends
      on `pointercancel`, so a scroll no longer selects blocks or drops the caret.
    - **A toolbar sits on top of the keyboard** while a line is edited (`_buildTouchbar`): to-do,
      bullet and section heading (a second tap turns the line back into text), outdent and
      indent, move up and down, the block menu, and ✓ to put the keyboard away. It follows the
      visual viewport, which is what the keyboard shrinks, repositioned at most once a frame while
      the page scrolls; it scrolls the edited line into view only when the keyboard opens or the
      line moves, never against the reader's own scroll. Its buttons never take the focus. Their icons are
      Font Awesome's, so every page that mounts the editor has to load that stylesheet.
    - **The handle is always shown, inside the row**, and dragging by it starts after a 300 ms
      hold — moving sooner lets the page scroll (`touch-action: pan-y`, then a non-passive
      `touchmove` once armed). That listener is bound to each handle only, never to the list: a
      blocking touch listener makes the browser wait for the page before any scroll that starts
      over it. A short tap opens the block menu as before.
    - **Menus open where they can be seen** (`_placeMenu`): above their anchor when the keyboard
      and the toolbar hide the space below, as tall as the room left, and scrolling past that.
    - The gap between lines is padding of the line below rather than margin, lines are a little
      taller, and the checkbox and menu items are bigger (styles.css, `@media (pointer: coarse)`).

28. **The export is for reading, not for restoring.** `GET /integrations/export`
    ([app/integrations/export.py](../app/integrations/export.py)) answers a zip of Markdown files:
    one per project (`projects/`, archived ones in `projects/archived/`) with its data on top -
    front matter (status, flags, rhythm, deadline, what it waits for, its group), its sessions
    ahead and behind, its tracked entries - and its plan and archived plan sections underneath,
    exactly as written; plus `tasks.md`, `day-notes.md`, `inbox.md`, `mood.md`,
    `time-tracking.md`, `timeline.md` and `calendars.md`. It is shaped for a person or an
    assistant to read and pick files from, so nothing parses it back and there is no import.
    **Calendar addresses are left out on purpose**: a private iCal URL is a credential, and the
    zip is made to be handed on, so `calendars.md` lists names only. The zip is built in memory
    from one query per table.

29. **Over MCP a private project is withheld, not veiled.** `/mcp` ([app/mcp/](../app/mcp/)) is a
    Model Context Protocol server in its stateless Streamable HTTP form: each JSON-RPC message is
    one POST answered with JSON, spoken directly rather than through the `mcp` package (which
    needs an ASGI server). Two credentials reach it, both off until the account page turns them
    on: `POST /mcp` with `Authorization: Bearer <mcp_token>` for Claude Code, and
    `POST /mcp/<mcp_url_secret>` for a claude.ai connector, which cannot send a header. Neither
    is `api_token`, so cutting Claude off leaves the menu bar app working.
    - **Private projects** ([app/mcp/tools.py](../app/mcp/tools.py)): listed, booked, timed and
      configured like any other, but their thoughts, plan, archived plan, the plan's first heading
      (wherever a block or timer would quote it), the milestone they wait for and their sessions'
      descriptions all read `[private]`. update_project refuses their thoughts and plan, filing an
      inbox item into one is refused, nothing can change `is_private`, and a project created here
      is never private. Every read goes through `_hidden`/`_step`, so that rule lives in one place.
    - **Reads are serialised field by field** in tools.py, never passed on from the pages' JSON,
      so a field added to a page later does not reach Claude unless it is added there too.
    - **Writes go through the pages' own JSON endpoints** (`_through`): a nested request on the
      same app context, with `current_user` (and the API's `g.api_user`) set to the credential's
      owner, so a booking from Claude obeys the one-block-a-day rule exactly as a click does. Only the
      keys in `PASSED_THROUGH` come back from those answers. The project settings, whose
      endpoints answer with a redirect and a flash, are written in tools.py directly.
    - The tests in [tests/test_mcp.py](../tests/test_mcp.py) mark every private field with one
      word and check that no answer from any tool contains it
      (`python -m unittest discover tests`).

30. **In new plan mode a section is a mini-project, but the sessions stay the project's.**
    The settings switch `is_new_plan_mode` ([app/projects/mini_projects.py](../app/projects/mini_projects.py)).
    Every `# ` section with a title but the last gets a `ProjectMiniProject` row; the last stays a
    plain list. Headings have no ids, so `sync_mini_projects` ties rows to sections by title first,
    then by position for a section renamed where it stands; anything else is a new row, and a row
    whose section is gone (deleted, archived) is dropped. It runs on every plan save, on archive and
    restore, on opening the project page and in get_project/update_project over MCP.
    The block editor draws the strip under each heading (deadline, days open, sessions done /
    needed) and matches it to its heading the same way; the Markdown editor mode shows none.
    A session can be booked for the whole project or for one mini-project
    (`ProjectDaySlot.planned_mini_project_id`): the block picker lists every mini-project on its
    own row after its project, and the strip's planned-sessions chip opens the session picker
    (point 31) for that mini-project. Either way it is a session of the
    project, under the same one-block-a-day rule; a mini-project's session shows its title as the
    block's step. A session ticked done counts towards the mini-project it was planned for, or else
    the first one that still needs one (`credit_session`, called wherever `is_done` changes), and
    remembers it in `ProjectDaySlot.mini_project_id`, so reopening, failing or moving it to another
    day takes it back. Sessions done = the done bookings credited to it; there is no manual
    correction. The strip reads "done / planned / needed": planned is done plus the sessions
    booked for it from today on (`sessions_planned`), amber while it is short of needed. A
    mini-project short of needed is listed in the home page's Not scheduled list under its
    project, with how many are still to plan (`unscheduled_mini_projects` in slots.py), and over
    MCP in get_today's `mini_projects_to_plan`.
    Ticking done the last session planned for a mini-project, when it had at least as many
    planned as it needs, answers with `archive_offer` (`archive_offer` in mini_projects.py, from
    both done endpoints): the project page and the schedule archive then ask whether to archive
    it ([app/static/js/mini-project-archive-offer.js](../app/static/js/mini-project-archive-offer.js)),
    after the next-session question, which stays as it was. A yes posts `mini_project_id` to
    archive-section, which archives the section at that mini-project's position. Archiving drops
    the row: its bookings stay the project's. A section restored from the plan's archive goes back
    to the top of the plan (before the first `# `, below any text above it), so in new plan mode
    it is the first mini-project again rather than the last section's plain list.
    Switching the mode off keeps the plan and the bookings, makes the nearest mini-project deadline
    from today on the project's deadline (unless the project's own comes first), and drops the rows.
    Over MCP: `is_new_plan_mode` and `mini_projects` in get_project (titles are plan text, so
    `[private]` for a private project) with their sessions, the switch in update_project,
    update_mini_project, book_session's `mini_project_id`, set_session_state's `archive_offer`,
    archive_mini_project and restore_plan_section (both refused for a private project).

    **A session of the whole project is a reserved one.** In new plan mode a session booked
    for no mini-project (`planned_mini_project_id` None) is no new kind of booking, only shown as
    one: a block kept for the project while it is open which mini-project gets it
    (`is_reserved` / `reserved_sessions` in mini_projects.py). Every block that shows it - the
    home page's cards, the schedule's sheets, the project page's Planned sessions - draws it
    dashed and names its step "Reserved session"; the strip's chip and the home page's Not
    scheduled list say how many there are to assign. Planning the project itself books reserved
    sessions ("Reserve a session"); planning a mini-project lists the project's reserved ones
    with "Assign here". `POST /projects/schedule/session-mini-project` (`set_planned_mini_project`
    in slots.py) gives one to a mini-project, or with an empty `assign` reserves it again - only a
    session still to come, neither done nor failed. Over MCP: `is_reserved` on blocks and planned
    sessions, `reserved_sessions` in get_project, and assign_session.

31. **One session picker for every way a session gets planned.**
    [day-planner.js](../app/static/js/day-planner.js) opens on anything carrying
    `[data-plan-session]` (the project page's plan button, the Not scheduled list, the
    next-session question) and through `window.SessionPlanner.open(projectId, title,
    miniProjectId)` (a mini-project's strip). It is a month calendar, Monday first, six weeks a
    page from `GET /projects/<id>/schedule-window?start=&days=&mini_project_id=`
    (`_schedule_window_payload`, up to `PLANNER_MAX_DAYS`): each day with its three blocks as
    bars - free (dashed), taken by anything else (grey, whether another project, a task or
    another mini-project's session: nothing to tell apart while planning), this project's session
    by state (amber planned, green done; a failed or missed one grey, since it counts for nothing; dashed amber reserved, since
    a reserved one can still be given to the mini-project) - the deadline (the project's, or the
    mini-project's) in the schedule's purple with the days after it greyed - and so is every day
    before today without a session of it done - and chips above it for the deadline, the
    next session or done / planned / needed, and the reserved count. Beside it the chosen day's
    blocks with Take / Reserve / Book, Assign here / Unassign, an "Assign to…" select and the ×,
    and under that the sessions and (planning a mini-project) the project's reserved sessions.
    Every write sends `window_start`/`window_days` and is answered with the same month again.
    Days before today come along to be read, never booked. The picker behind an empty block
    (`openSlotPicker`) uses the same frame and colours: each project's row ends in a fortnight
    strip of its sessions and deadline (the days after it grey) around the day being filled (`sessions`, `deadline`,
    `is_reserving` from `slot_candidates`). The dialog loads no icon font, since it opens on
    pages without one.

32. **A matter is a project row with its own page and its own rule.** Matters
    (`Project.is_matter`, [app/matters/](../app/matters/)) are meant to replace projects and tasks
    in time. Being project rows, their sessions are ordinary bookings - the picker offers them,
    the planner books them, the schedule and the home blocks show them ("Matter", and the
    deadline) - and their timer, deadline (`session_deadline`) and waiting
    (`waiting_for_project_id`) are the project's columns. What differs:
    - **Status** (`matter_state` in [service.py](../app/matters/service.py)): OK when any one of
      these holds - enough sessions planned (done bookings plus those from today on that are
      neither done nor failed, at least `sessions_needed`), postponed (`postponed_until` after
      today), or waiting for another matter that is still open. Otherwise it **needs attention**.
      Done is a third status. Nothing is stored; it is worked out on every read.
    - **Kept out of the project lists**: Not scheduled, the Projects tabs (table, timeline,
      waiting diagram), Archived projects, group members, a project's waiting choices,
      list_projects over MCP. The switcher still lists them, and `/projects/<id>` of a matter
      redirects to `/matters/<id>`, so every link to a booking's project lands right. A matter has
      no rhythm: it is never behind its sessions a week (`is_behind_frequency`, the board's
      `data-session-gap` is empty), and its deadline is not cleared by a session done after it
      (`clear_past_deadline`).
    - **Its page** ([matter_detail.html](../app/templates/matters/matter_detail.html)): the plan
      column is one timeline - the matters before it in its chain (dashed; done ones struck
      through), the plan as one block (the project page's block editor, saved through
      `POST /matters/<id>/edit`), the deadline after it, then the matters waiting on it. The side
      column has the status with the three conditions (the plan block itself has no summary
      chips: the side column says it all), the sessions (needed is a stepper; done ones green, failed and missed ones
      grey, from `past_sessions` in service.py), "Done
      when" in place of Thoughts, and the time tracked. ✓ Mark done is a menu of two:
      **Session done** ticks today's session (green, "Done", on Home and the schedule) and
      leaves the matter open (`POST /matters/<id>/session-done`, `done` 1 or 0 to open it
      again; greyed when there is no session today or it failed); **Matter done** archives it,
      ticks its session today done unless it failed, and deletes its sessions on later days,
      freeing their blocks (`mark_done` in service.py). When it would change any session, a
      window lists them first - the ones ticked, the ones deleted - from the same
      `done_effects` that `mark_done` acts on (`done_warning`). Reopen only reopens the matter: its
      sessions stay as they are, and the let-go ones stay gone.
    - **Waiting** is matter to matter only, one at most, never in a circle (`waits_on`). Waiting
      for a matter that is done no longer makes it OK, but the link stays so the chain still reads
      from its start.
    - **The Matters tab** (`/matters/`): Chains - every open matter laid out like the Projects
      page's waiting diagram (`diagram` in service.py), with the done matters an open one still
      waits behind drawn faded - Needs attention, and Done. A matter postponed to a later day
      that heads its chain (it waits for no open matter) is not drawn in the diagram, and neither
      is any open matter waiting behind it: nothing in that chain can move before it comes back.
      Each is listed under **Postponed** below the diagram, by the day it comes back (within a
      week, then later), with Change and "Bring back now", and the matters waiting behind it as
      sub-rows under it, indented by depth, saying only "waits for it" (or their own
      postponement, when it outlasts the head's). A postponed matter further down a chain whose
      head is not postponed stays in the diagram, since taking it out would break the chain.
    - **Close?** (`postpone`, `suggests_close` in service.py): every postponement that puts the
      matter off to a later day than it was (than today, when it was not postponed) adds one to
      `postpone_count`; pulling it earlier or clearing it does not. From the third
      (`CLOSE_AFTER_POSTPONES`) an open matter wears a red "Close?" badge (`close_badge` in
      [_macros.html](../app/templates/matters/_macros.html)) wherever it is named: its page's
      header and chain, a note in its Status card pointing at Matter done, the diagram's nodes,
      the Postponed rows and the matters waiting behind them, and the attention list on Home and
      the Needs attention tab. A done matter has none.
    - **The last planned session** (`last_session_offer` in service.py,
      [matter-last-session.js](../app/static/js/matter-last-session.js)): ticking off a matter's
      session with nothing open booked for it after that day (from today on) asks what next, in
      a window of three - **Matter done** (closes it), **Plan more sessions** (the session is
      ticked and the matter page opens with its planner, `?plan=1`), **Only the session**. The
      likelier answer leads: Matter done once it has its sessions needed done, Plan more while it
      is short. The matter page asks before it ticks (Session done; closing the window leaves the
      session as it was); the schedule archive asks after, from `matter_offer` in
      `POST /projects/schedule/session-done`'s answer (Matter done there posts
      `/matters/<id>/done` as JSON).
    - **Home**: **+ Matter** beside "Today" asks for a name in place
      ([new-matter.js](../app/static/js/new-matter.js)), posts it to `/matters/create` and lands on
      the new matter's page. "Matters needing attention" sits before Calendar & notes while there is any, each
      with why, Postpone (a few days, a week or two, or a date) and Plan.
    - **Export**: `matters/` and `matters/done/`, a project's file layout with `kind: matter` (and `postponed_times` once it has been put off).
    - **MCP**: list_matters, get_matter (plan, done when, planned and past sessions, chain, tracked time), create_matter,
      update_matter, set_matter_done, delete_matter (each matter with `is_postponed`, true while
      `postponed_until` is after today, `postpone_count` and `suggests_close`; the server's
      instructions say to ask whether to close one that suggests it before postponing it
      again); set_session_state returns `matter_offer` (with a note to ask the user the same
      three-way question, and no "plan its next session" warning) for a matter's last planned
      session; get_today's `matters_needing_attention`;
      book_session takes a matter's id; `is_matter` on block options and booked sessions.
      Matters are never private.

Things not determined (literally "I don't know"):
- [app/templates/icons.html](../app/templates/icons.html) is not rendered by anything — purpose unknown.
- `app.config.get("SKIP_DB_BOOTSTRAP")` in [app/__init__.py:221](../app/__init__.py#L221) references a key
  that `Config` never sets — only the environment-variable variant works.
