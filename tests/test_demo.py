"""
The demo's sample content: every state a matter can be in has to be there, since
the demo is where a visitor goes to see what the README describes.

Run with ``python -m unittest discover tests`` from the repository root.
"""

import os
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

from sqlalchemy.exc import SQLAlchemyError

_DB_DIR = tempfile.mkdtemp(prefix="demo-test-")
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_DB_DIR, 'app.db')}"
os.environ.setdefault("SECRET_KEY", "test")

from app import create_app  # noqa: E402
from app.demo import seed_demo_data  # noqa: E402
from app.extensions import db  # noqa: E402
from app.matters.service import matter_state, suggests_close  # noqa: E402
from app.models import Project, Task, User  # noqa: E402
from config import Config  # noqa: E402

EMAIL = "sample@example.com"


class DemoMattersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config["DEFAULT_LOGIN_EMAIL"] = EMAIL
        cls.app.config["DEFAULT_LOGIN_PASSWORD"] = "sample"

    def setUp(self):
        self.context = self.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        seed_demo_data(self.app, reset=True)
        user = User.query.filter_by(email=EMAIL).one()
        found = Project.query.filter_by(user_id=user.id, is_matter=True).all()
        self.matters = {matter.title: matter for matter in found}

    def tearDown(self):
        db.session.rollback()

    def test_every_state_is_shown(self):
        states = {title: matter_state(matter)["status"] for title, matter in self.matters.items()}
        self.assertEqual(
            states,
            {
                "Physics lab report": "attention",
                "Algebra problem set 5": "attention",
                "Lab presentation": "ok",
                "Plan the ski trip": "ok",
                "Scholarship application": "ok",
                "Renew the passport": "ok",
                "Set up the new laptop": "done",
            },
        )

    def test_the_postponed_one_asks_whether_to_close(self):
        closing = [title for title, matter in self.matters.items() if suggests_close(matter)]
        self.assertEqual(closing, ["Renew the passport"])

    def test_seeding_again_with_reset_leaves_one_set(self):
        seed_demo_data(self.app, reset=True)
        user = User.query.filter_by(email=EMAIL).one()
        self.assertEqual(Project.query.filter_by(user_id=user.id, is_matter=True).count(), 7)

    def test_there_are_no_projects_or_tasks(self):
        user = User.query.filter_by(email=EMAIL).one()
        self.assertEqual(Project.query.filter_by(user_id=user.id, is_matter=False).count(), 0)
        self.assertEqual(Task.query.filter_by(user_id=user.id).count(), 0)


class DemoPagesTest(unittest.TestCase):
    """What the demo leaves out, and that an ordinary installation keeps it."""

    HIDDEN = ("/tasks", "/inbox/capture", "/projects/timeline-view", "/projects/archived", "/projects/create", "/projects/tags")

    def _client(self, demo):
        with mock.patch.object(Config, "DEMO_MODE", demo):
            app = create_app()
        app.config.update(DEFAULT_LOGIN_EMAIL=EMAIL, DEFAULT_LOGIN_PASSWORD="sample")
        with app.app_context():
            seed_demo_data(app, reset=True)
        client = app.test_client()
        self.login_page = client.get("/auth/login").get_data(as_text=True)
        answer = client.post("/auth/login", data={"email": EMAIL, "password": "sample"})
        self.assertEqual(answer.status_code, 302)
        return client

    def test_the_demo_shows_matters_only(self):
        client = self._client(demo=True)
        self.assertFalse("About the project" in self.login_page)
        for address in self.HIDDEN:
            answer = client.get(address)
            self.assertEqual((address, answer.status_code), (address, 302))
            self.assertTrue(answer.headers["Location"].endswith("/matters/"), address)
        home = client.get("/").get_data(as_text=True)
        self.assertTrue("Matters needing attention" in home)
        for gone in ("data-inbox-list", "Not scheduled", "Show tags", "data-task-list", 'href="/tasks"', "project-switcher-button"):
            self.assertFalse(gone in home, gone)
        self.assertFalse("data-task-list" in client.get("/projects/schedule").get_data(as_text=True))

    def test_without_demo_mode_everything_stays(self):
        client = self._client(demo=False)
        for address in self.HIDDEN:
            self.assertEqual((address, client.get(address).status_code), (address, 200))
        home = client.get("/").get_data(as_text=True)
        for kept in ("data-inbox-list", "Not scheduled", "Show tags", "data-task-list", 'href="/tasks"', "project-switcher-button"):
            self.assertTrue(kept in home, kept)


class DemoDailyRefreshTest(unittest.TestCase):
    """The first visit of a day rebuilds the sample data; the rest leave it alone."""

    FETCH = {"X-Requested-With": "fetch"}

    def setUp(self):
        self.app = self._app(demo=True)
        with self.app.app_context():
            seed_demo_data(self.app, reset=True)
        self._age()

    def _app(self, demo):
        with mock.patch.object(Config, "DEMO_MODE", demo):
            app = create_app()
        app.config.update(DEFAULT_LOGIN_EMAIL=EMAIL, DEFAULT_LOGIN_PASSWORD="sample")
        return app

    def _age(self):
        """Make the data look a day old, with a matter that a reset removes."""
        with self.app.app_context():
            user = User.query.filter_by(email=EMAIL).one()
            user.created_at -= timedelta(days=1)
            db.session.add(Project(owner=user, title="Left from yesterday", short_goal="", long_goal="", is_matter=True))
            db.session.commit()

    def _signed_in(self, app=None):
        client = (app or self.app).test_client()
        client.post("/auth/login", data={"email": EMAIL, "password": "sample"})
        return client

    def _titles(self):
        with self.app.app_context():
            return {matter.title for matter in Project.query.join(User).filter(User.email == EMAIL)}

    def test_the_first_visit_waits_and_then_opens_the_page_asked_for(self):
        client = self._signed_in()
        answer = client.get("/matters/?tab=all")
        self.assertEqual(answer.status_code, 302)
        waiting = client.get(answer.headers["Location"])
        self.assertEqual(waiting.status_code, 200)
        self.assertIn('data-next="/matters/?tab=all"', waiting.get_data(as_text=True))
        self.assertIn("Left from yesterday", self._titles())

        self.assertEqual(client.post("/demo/refresh", headers=self.FETCH).get_json(), {"ok": True})
        self.assertNotIn("Left from yesterday", self._titles())
        self.assertEqual(len(self._titles()), 7)
        home = client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("Welcome back.", home.get_data(as_text=True))

    def test_other_visitors_stay_signed_in(self):
        first, second = self._signed_in(), self._signed_in()
        first.post("/demo/refresh", headers=self.FETCH)
        self.assertEqual(second.get("/").status_code, 200)

    def test_fresh_data_is_left_alone(self):
        client = self._signed_in()
        client.post("/demo/refresh", headers=self.FETCH)
        with self.app.app_context():
            user = User.query.filter_by(email=EMAIL).one()
            db.session.add(Project(owner=user, title="From today", short_goal="", long_goal="", is_matter=True))
            db.session.commit()
        client.post("/demo/refresh", headers=self.FETCH)
        self.assertIn("From today", self._titles())
        self.assertEqual(client.get("/demo/refresh").status_code, 302)

    def test_a_failure_lets_the_visitor_in_with_the_old_data(self):
        client = self._signed_in()
        with mock.patch("app.demo._seed_matters", side_effect=SQLAlchemyError("no")):
            with self.assertLogs(self.app.logger, "ERROR"):
                answer = client.post("/demo/refresh", headers=self.FETCH)
        self.assertEqual(answer.status_code, 500)
        self.assertIn("Left from yesterday", self._titles())
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(self._signed_in().get("/").status_code, 302)

    def test_it_never_leads_off_the_site(self):
        client = self._signed_in()
        for target in ("https://example.com/", "//example.com", "/\\example.com", "/\t/example.com"):
            page = client.get("/demo/refresh", query_string={"next": target}).get_data(as_text=True)
            self.assertIn('data-next="/"', page, target)

    def test_signed_out_and_ordinary_installations_have_none_of_it(self):
        self.assertEqual(self.app.test_client().post("/demo/refresh", headers=self.FETCH).status_code, 401)
        self.assertIn("Left from yesterday", self._titles())
        client = self._signed_in(self._app(demo=False))
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.post("/demo/refresh").status_code, 404)
        self.assertIn("Left from yesterday", self._titles())


if __name__ == "__main__":
    unittest.main()
