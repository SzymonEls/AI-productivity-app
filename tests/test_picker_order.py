"""
The block picker on the schedule lists the projects with no session after today
first, then the ones with a deadline - the nearest first - and the rest last.
"""

from datetime import timedelta

from test_mcp import McpTestCase

from app.extensions import db
from app.models import Project, ProjectDaySlot
from app.projects.slots import slot_candidates, today_local


class PickerOrderTests(McpTestCase):
    def _project(self, title, deadline=None, booked_in=None):
        project = Project(owner=self.user, title=title, short_goal="", long_goal="", session_deadline=deadline)
        db.session.add(project)
        db.session.flush()
        if booked_in is not None:
            db.session.add(
                ProjectDaySlot(
                    user_id=self.user.id,
                    project_id=project.id,
                    slot_date=today_local() + timedelta(days=booked_in),
                    slot="C",
                )
            )
        return project

    def test_unplanned_then_deadlines_then_the_rest(self):
        today = today_local()
        self._project("Alpha planned", booked_in=3)
        self._project("Beta late deadline", deadline=today + timedelta(days=9), booked_in=4)
        self._project("Gamma near deadline", deadline=today + timedelta(days=2), booked_in=5)
        # Booked only today: nothing after it, so still unplanned.
        self._project("Zeta booked today only", booked_in=0)
        # The public project from the base case has no booking at all.
        db.session.commit()

        candidates = slot_candidates(self.user.id, today + timedelta(days=1), "A")
        titles = [entry["title"] for entry in candidates]
        self.assertEqual(
            titles,
            [
                "Public project",
                "Zeta booked today only",
                "Gamma near deadline",
                "Beta late deadline",
                "Alpha planned",
            ],
        )
        self.assertEqual([entry["group"] for entry in candidates], [0, 0, 1, 1, 2])
