# Productivity app

A self-hosted web app for planning studies and projects. Work is split into matters, each with a plan, a deadline and the number of sessions it needs, and every day has just three blocks to put those sessions in. Claude can read and plan all of it through the app's own MCP server.

**[Live demo](https://demo1.sze.one)** (read-only, the login form is already filled in)

![Home page: today's three blocks and the matters that need attention](https://raw.githubusercontent.com/SzymonEls/AI-productivity-app/main/docs/home.png)

## Why

To-do lists grow faster than they shrink. This app works the other way round: a day has room for three sessions, so planning means choosing. It decides nothing for you. It only shows what does not fit yet: a matter with too few sessions booked, a project that has gone quiet, a deadline with nothing planned before it.

I built it for myself and use it every day.

## How it works

1. **Open a matter**: a lab report, a trip, a piece of paperwork. Give it a plan in Markdown, the number of sessions it needs and, if there is one, a deadline.
2. **Book its sessions** in the day's blocks: A and B for real work, C as a spare.
3. **Check Home.** A matter is OK when it has enough sessions planned, is postponed, or waits for another matter. Otherwise it is listed under *Matters needing attention*, with the reason.

![A matter: its plan, deadline, sessions and the matter waiting for it](https://raw.githubusercontent.com/SzymonEls/AI-productivity-app/main/docs/matter.png)

## Features

**Planning**

- **Matters** can wait for one another, and the Matters tab draws those chains as a diagram. One postponed for the third time asks whether to close it instead.
- **Projects** are for work without an end date: a long Markdown plan with checkable steps, and a minimum number of sessions a week. Several can be grouped into one session, and a plan's sections can become mini-projects with their own deadlines.
- **Schedule** shows a month of days as a drag-and-drop board. *Day off* moves everything planned one day later.
- **Tasks** hold the small things, on a day or on none, and can repeat.
- **Inbox** catches a thought before you decide where it belongs.

**Looking back**

- **Time tracking** runs a timer per project or matter, with daily and weekly totals.
- **Health and mood** show how many of last week's sessions were done and how the days felt.
- **Archive** keeps past days, and an export downloads everything as Markdown files.

**Fitting in**

- **Calendars** subscribed by iCal address show their events beside the blocks.
- **PWA**: installs on a phone or a computer, and is designed for the phone first.
- **Safe mode** hides the contents of private projects when someone is looking at your screen.
- **JSON API** with its own token, used by a macOS menu bar timer.

## Claude over MCP

The app is an MCP server with 36 tools. Claude can read the plans, book and move sessions, manage matters, tasks, notes and the inbox, and run the timer. For example:

> I have three matters without sessions. Suggest where they fit this week, and keep Sunday free.

- **Private projects stay private.** Claude sees their title, settings and bookings, never what is written in them. The tests check this on the answers of every tool.
- **The same rules apply.** A booking made by Claude goes through the same endpoints as a click, so it cannot break a rule the interface enforces.
- **Off by default.** Turn it on from the account page, which gives you a URL for a claude.ai connector and a ready command for Claude Code. Each can be revoked separately.

The protocol is implemented directly in Flask, without an MCP library: [app/mcp](https://github.com/SzymonEls/AI-productivity-app/tree/main/app/mcp).

## Stack

| | |
|---|---|
| Backend | Python, Flask 3, SQLAlchemy, Alembic |
| Database | SQLite, one file |
| Frontend | Jinja templates, vanilla JavaScript, Bootstrap |
| Running it | Docker, Gunicorn, behind a reverse proxy such as nginx |

## Run it locally

```bash
git clone https://github.com/SzymonEls/AI-productivity-app.git
cd AI-productivity-app
python -m venv .venv && source .venv/bin/activate   # .venv\Scripts\activate on Windows
pip install -r requirements.txt
cp app/instance/.env.example app/instance/.env      # every setting is described there
python run.py
```

Open `http://127.0.0.1:5001` and register an account. The database is created on the first run.

Run the tests with:

```bash
python -m unittest discover tests
```

## Deploy with Docker

You only need [docker-compose.yml](docker-compose.yml) on the server, as the image is built straight from this repository:

```bash
docker network create reverse_proxy   # once, if you do not have it yet
docker compose up -d --build
```

- **No port is published.** The reverse proxy joins the `reverse_proxy` network and reaches the container by name (`productivity` by default) on port 8000.
- **Data lives in `app/instance`** next to the compose file: the database and the `.env`. On the first start the container writes a `.env` with a random `SECRET_KEY`, and every start runs the migrations.
- **After you register,** set `REGISTRATION_ENABLED=false` in that `.env` and restart, so nobody else can create an account.

To run a read-only demo like the one above, see [demo/example](demo/example/README.md).

## Docs

- [Architecture](docs/ARCHITECTURE.md): structure, data model and the parts that are not obvious.
- [Change checklist](docs/CHANGE-CHECKLIST.md): conventions and what to tick off for each kind of change.
