# Example demo database

`app.db` is a ready-made SQLite database for the read-only demo: one account, seven matters
covering every state the Matters tab can show, today's A/B/C blocks plus a few sessions before and
after, and two weeks of tracked work sessions. The demo shows matters only: projects, tasks and the
inbox are left out while `DEMO_MODE` is on.

| | |
|---|---|
| Email | `demo@example.com` |
| Password | `demo` |
| Schema | at migration `20261216_0046` |

It is a convenience copy, not the source of truth: it was produced by
`flask --app run.py seed-demo`, and that command is what a deployed demo runs on first boot
([docker-entrypoint.sh](../../docker-entrypoint.sh)). Regenerate it rather than editing it.

## Using it

Drop it in and start the app with demo mode on:

```bash
cp demo/example/app.db app/instance/app.db
```

```bash
DEMO_MODE=1 DEFAULT_LOGIN_EMAIL=demo@example.com DEFAULT_LOGIN_PASSWORD=demo REGISTRATION_ENABLED=false flask --app run.py run
```

## Rebuilding it

```bash
rm -f demo/example/app.db && DEMO_MODE=1 DEFAULT_LOGIN_EMAIL=demo@example.com DEFAULT_LOGIN_PASSWORD=demo DATABASE_URL=sqlite:///demo/example/app.db flask --app run.py seed-demo
```

## Keeping the dates fresh

Everything dated is seeded relative to the moment the file is built, so a day later its "today"
is in the past. The app takes care of that itself: the first time someone opens the demo on a new
day, after signing in, a waiting page rebuilds the sample data and then opens the page they asked
for. There is nothing to schedule. This works for the demo account only, the one named by
`DEFAULT_LOGIN_EMAIL` and `DEFAULT_LOGIN_PASSWORD`.

To rebuild it by hand:

```bash
docker compose exec web flask --app run.py seed-demo --reset
```

The password here is public on purpose. The account holds nothing but the content above, and in
demo mode every write a visitor can make, including changing the password, is refused.
