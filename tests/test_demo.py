"""
The demo's sample content: every state a matter can be in has to be there, since
the demo is where a visitor goes to see what the README describes.

Run with ``python -m unittest discover tests`` from the repository root.
"""

import os
import tempfile
import unittest

_DB_DIR = tempfile.mkdtemp(prefix="demo-test-")
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_DB_DIR, 'app.db')}"
os.environ.setdefault("SECRET_KEY", "test")

from app import create_app  # noqa: E402
from app.demo import seed_demo_data  # noqa: E402
from app.extensions import db  # noqa: E402
from app.matters.service import matter_state, suggests_close  # noqa: E402
from app.models import Project, User  # noqa: E402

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
        self.assertEqual(Project.query.filter_by(user_id=user.id, is_matter=True).count(), 6)


if __name__ == "__main__":
    unittest.main()
