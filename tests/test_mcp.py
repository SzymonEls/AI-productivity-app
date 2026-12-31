"""
The MCP endpoint, and above all the promise it makes about private projects:
nothing written in one leaves the server, and nothing in one is changed.

Run with ``python -m unittest discover tests`` from the repository root. Each
run builds a fresh SQLite database in a temporary folder through the real
migrations.
"""

import json
import os
import tempfile
import unittest
from datetime import timedelta

_DB_DIR = tempfile.mkdtemp(prefix="mcp-test-")
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_DB_DIR, 'app.db')}"
os.environ.setdefault("SECRET_KEY", "test")

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import InboxItem, Project, ProjectDaySlot, ProjectMiniProject, ProjectTimeEntry, User  # noqa: E402
from app.mcp import tools  # noqa: E402
from app.projects.slots import today_local  # noqa: E402

# Every piece of a private project's contents carries this marker, so one
# substring check over an answer finds a leak wherever it came from.
SECRET = "SECRET"


class McpTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config["TESTING"] = True

    def setUp(self):
        self.ctx = self.app.app_context()
        self.ctx.push()
        for table in reversed(db.metadata.sorted_tables):
            if table.name != "alembic_version":
                db.session.execute(table.delete())
        db.session.commit()

        self.user = User(username="owner", email="owner@example.com")
        self.user.set_password("pw")
        self.user.regenerate_mcp_credential("token")
        self.user.regenerate_mcp_credential("url")
        db.session.add(self.user)

        self.public = Project(
            owner=self.user,
            title="Public project",
            short_goal="open thoughts",
            long_goal="# Write chapter one\n- [ ] outline",
        )
        self.private = Project(
            owner=self.user,
            title="Hidden project",
            short_goal=f"{SECRET} thoughts",
            long_goal=f"# {SECRET} step\n- [ ] {SECRET} todo",
            archived_long_goal=f"# {SECRET} archived",
            is_private=True,
        )
        db.session.add_all([self.public, self.private])
        db.session.flush()
        # The private project waits for the public one at a milestone of its own.
        self.private.waiting_for_project_id = self.public.id
        self.private.waiting_for_note = f"{SECRET} milestone"
        today = today_local()
        db.session.add(ProjectDaySlot(user_id=self.user.id, project_id=self.private.id, slot_date=today, slot="A"))
        db.session.add(
            ProjectDaySlot(
                user_id=self.user.id, project_id=self.private.id, slot_date=today + timedelta(days=2), slot="B"
            )
        )
        db.session.add(InboxItem(user_id=self.user.id, body="a thought to file"))
        db.session.commit()

        self.client = self.app.test_client()
        self.headers = {"Authorization": f"Bearer {self.user.mcp_token}"}
        self.answers = []

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()

    # --- helpers ---

    def rpc(self, method, params=None, headers=None, path="/mcp"):
        response = self.client.post(
            path,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
            headers=self.headers if headers is None else headers,
        )
        self.answers.append(response.get_data(as_text=True))
        return response

    def call(self, name, **arguments):
        response = self.rpc("tools/call", {"name": name, "arguments": arguments})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        result = response.get_json()["result"]
        return json.loads(result["content"][0]["text"])

    def assertNoSecretLeaked(self):
        for answer in self.answers:
            self.assertNotIn(SECRET, answer)


class AuthenticationTests(McpTestCase):
    def test_no_credential_is_refused(self):
        self.assertEqual(self.rpc("ping", headers={}).status_code, 401)

    def test_api_token_does_not_open_mcp(self):
        response = self.rpc("ping", headers={"Authorization": f"Bearer {self.user.api_token}"})
        self.assertEqual(response.status_code, 401)

    def test_url_secret_works_and_a_wrong_one_does_not(self):
        self.assertEqual(self.rpc("ping", headers={}, path=f"/mcp/{self.user.mcp_url_secret}").status_code, 200)
        self.assertEqual(self.rpc("ping", headers={}, path="/mcp/not-the-secret").status_code, 401)

    def test_switching_one_off_leaves_the_other(self):
        secret = self.user.mcp_url_secret
        self.user.disable_mcp_credential("token")
        db.session.commit()
        self.assertEqual(self.rpc("ping").status_code, 401)
        self.assertEqual(self.rpc("ping", headers={}, path=f"/mcp/{secret}").status_code, 200)

    def test_regenerating_retires_the_old_token(self):
        old = dict(self.headers)
        self.user.regenerate_mcp_credential("token")
        db.session.commit()
        self.assertEqual(self.rpc("ping", headers=old).status_code, 401)

    def test_foreign_origin_is_refused(self):
        headers = {**self.headers, "Origin": "https://evil.example"}
        self.assertEqual(self.rpc("ping", headers=headers).status_code, 403)


class ProtocolTests(McpTestCase):
    def test_initialize_and_list(self):
        answer = self.rpc("initialize", {"protocolVersion": "2025-06-18"}).get_json()["result"]
        self.assertEqual(answer["protocolVersion"], "2025-06-18")
        self.assertIn("tools", answer["capabilities"])
        names = {entry["name"] for entry in self.rpc("tools/list").get_json()["result"]["tools"]}
        self.assertTrue({"get_today", "get_project", "book_session", "update_project"} <= names)

    def test_notification_gets_202(self):
        response = self.client.post(
            "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=self.headers
        )
        self.assertEqual(response.status_code, 202)

    def test_unknown_tool_is_an_error(self):
        self.assertIn("error", self.rpc("tools/call", {"name": "nope"}).get_json())


class PrivacyTests(McpTestCase):
    def test_no_read_tool_leaks_private_contents(self):
        today = today_local()
        self.call("get_today")
        self.call("list_projects", include_archived=True)
        project = self.call("get_project", project_id=self.private.id)["project"]
        self.call("get_schedule", start_date=(today - timedelta(days=3)).isoformat())
        self.call("block_options", date=(today + timedelta(days=5)).isoformat(), slot="C")
        self.call("list_tasks", include_done=True)
        self.call("list_inbox")

        self.assertEqual(project["thoughts"], tools.PRIVATE)
        self.assertEqual(project["plan"], tools.PRIVATE)
        self.assertEqual(project["archived_plan"], tools.PRIVATE)
        self.assertEqual(project["current_step"], tools.PRIVATE)
        self.assertEqual(project["waiting_for"]["milestone"], tools.PRIVATE)
        self.assertEqual(project["title"], "Hidden project")
        self.assertNoSecretLeaked()

    def test_public_project_is_read_in_full(self):
        project = self.call("get_project", project_id=self.public.id)["project"]
        self.assertEqual(project["thoughts"], "open thoughts")
        self.assertIn("Write chapter one", project["plan"])
        self.assertEqual(project["current_step"], "Write chapter one")

    def test_get_project_lists_planned_sessions(self):
        today = today_local()
        project = self.call("get_project", project_id=self.private.id)["project"]
        self.assertEqual(
            project["planned_sessions"],
            [
                {"date": today.isoformat(), "weekday": today.strftime("%A"), "slot": "A"},
                {
                    "date": (today + timedelta(days=2)).isoformat(),
                    "weekday": (today + timedelta(days=2)).strftime("%A"),
                    "slot": "B",
                },
            ],
        )
        public = self.call("get_project", project_id=self.public.id)["project"]
        self.assertEqual(public["planned_sessions"], [])

    def test_private_thoughts_and_plan_cannot_be_changed(self):
        for field in ("thoughts", "plan"):
            answer = self.call("update_project", project_id=self.private.id, **{field: "overwritten"})
            self.assertFalse(answer["ok"])
        db.session.refresh(self.private)
        self.assertTrue(self.private.short_goal.startswith(SECRET))
        self.assertTrue(self.private.long_goal.startswith(f"# {SECRET}"))

    def test_private_settings_can_still_be_planned(self):
        answer = self.call("update_project", project_id=self.private.id, sessions_per_week=2)
        self.assertTrue(answer["ok"], answer)
        db.session.refresh(self.private)
        self.assertEqual(self.private.sessions_per_week, 2)
        self.assertTrue(self.private.is_private)

    def test_privacy_cannot_be_switched_off(self):
        self.call("update_project", project_id=self.private.id, is_private=False, title="Still hidden")
        db.session.refresh(self.private)
        self.assertTrue(self.private.is_private)

    def test_created_projects_are_never_private(self):
        answer = self.call("create_project", title="New one", is_private=True)
        self.assertTrue(answer["ok"], answer)
        self.assertFalse(db.session.get(Project, answer["project"]["id"]).is_private)

    def test_inbox_item_cannot_be_filed_into_a_private_project(self):
        item = InboxItem.query.first()
        answer = self.call("file_inbox_item", item_id=item.id, project_id=self.private.id)
        self.assertFalse(answer["ok"])
        self.assertIsNotNone(db.session.get(InboxItem, item.id))
        db.session.refresh(self.private)
        self.assertNotIn("a thought to file", self.private.long_goal)

    def test_timer_on_a_private_project_hides_its_note(self):
        answer = self.call("start_timer", project_id=self.private.id)
        self.assertTrue(answer["ok"], answer)
        # The timer is started with the plan's first heading as its note, as on the pages.
        self.assertIn(SECRET, ProjectTimeEntry.query.first().description)
        self.assertEqual(answer["timer"]["note"], tools.PRIVATE)
        self.call("get_today")
        self.call("stop_timer")
        self.assertNoSecretLeaked()

    def test_writes_do_not_echo_private_contents(self):
        today = today_local()
        self.call("set_session_state", date=today.isoformat(), slot="A", state="done")
        self.call("move_session", from_date=(today + timedelta(days=2)).isoformat(), from_slot="B",
                  to_date=(today + timedelta(days=3)).isoformat(), to_slot="A")
        self.call("book_session", project_id=self.private.id, date=(today + timedelta(days=4)).isoformat(), slot="A")
        self.call("set_project_deadline", project_id=self.private.id, date=(today + timedelta(days=1)).isoformat())
        self.call("take_day_off", date=(today + timedelta(days=1)).isoformat())
        self.assertNoSecretLeaked()


class PlanningTests(McpTestCase):
    def test_booking_takes_one_block_a_day(self):
        today = today_local()
        first = self.call("book_session", project_id=self.public.id, date=(today + timedelta(days=1)).isoformat(), slot="A")
        self.assertTrue(first["ok"], first)
        # Any number of later days...
        for offset in (2, 5):
            later = self.call("book_session", project_id=self.public.id, date=(today + timedelta(days=offset)).isoformat(), slot="A")
            self.assertTrue(later["ok"], later)
        # ...but one block a day.
        same_day = self.call("book_session", project_id=self.public.id, date=(today + timedelta(days=1)).isoformat(), slot="B")
        self.assertFalse(same_day["ok"])
        taken = self.call("book_session", project_id=self.public.id, date=today.isoformat(), slot="A")
        self.assertFalse(taken["ok"])
        self.assertIn("Hidden project", taken["message"])

    def test_done_session_warns_when_nothing_is_next(self):
        today = today_local()
        self.call("book_session", project_id=self.public.id, date=today.isoformat(), slot="B")
        answer = self.call("set_session_state", date=today.isoformat(), slot="B", state="done")
        self.assertTrue(answer["ok"], answer)
        self.assertIn("plan its next session", answer["warning"])

    def test_done_session_is_quiet_with_later_sessions_planned(self):
        today = today_local()
        for offset, slot in ((0, "B"), (3, "A"), (6, "B")):
            booked = self.call("book_session", project_id=self.public.id, date=(today + timedelta(days=offset)).isoformat(), slot=slot)
            self.assertTrue(booked["ok"], booked)
        answer = self.call("set_session_state", date=today.isoformat(), slot="B", state="done")
        self.assertTrue(answer["ok"], answer)
        self.assertNotIn("warning", answer)

    def test_tasks_notes_and_inbox_round_trip(self):
        today = today_local().isoformat()
        task = self.call("add_task", title="Call the bank", due_date=today)["task"]
        self.assertTrue(self.call("update_task", task_id=task["id"], is_done=True)["ok"])
        note = self.call("add_day_note", date=today, text="Slept badly")["note"]
        self.assertTrue(self.call("delete_day_note", note_id=note["id"])["ok"])
        item = InboxItem.query.first()
        filed = self.call("file_inbox_item", item_id=item.id, project_id=self.public.id)
        self.assertTrue(filed["ok"], filed)
        db.session.refresh(self.public)
        self.assertIn("- [ ] a thought to file", self.public.long_goal)


if __name__ == "__main__":
    unittest.main()


class ListGroupTests(McpTestCase):
    def test_list_group_is_set_listed_and_cleared(self):
        answer = self.call("update_project", project_id=self.public.id, list_group="  Work   stuff ")
        self.assertTrue(answer["ok"], answer)
        db.session.refresh(self.public)
        self.assertEqual(self.public.list_group, "Work stuff")

        listed = self.call("get_project", project_id=self.public.id)
        self.assertIn("Work stuff", json.dumps(listed))

        self.call("update_project", project_id=self.public.id, list_group="")
        db.session.refresh(self.public)
        self.assertEqual(self.public.list_group, "")

    def test_create_project_takes_a_list_group(self):
        answer = self.call("create_project", title="Grouped", list_group="Home")
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(Project.query.filter_by(title="Grouped").one().list_group, "Home")


class NewPlanModeTests(McpTestCase):
    PLAN = "# Research\n- [ ] read\n\n# Prototype\n- [ ] build\n\n# Ideas\n- dark mode"

    def setUp(self):
        super().setUp()
        self.public.long_goal = self.PLAN
        db.session.commit()

    def minis(self, project=None):
        return self.call("get_project", project_id=(project or self.public).id)["project"]["mini_projects"]

    def test_switching_on_makes_every_section_but_the_last_a_mini_project(self):
        answer = self.call("update_project", project_id=self.public.id, is_new_plan_mode=True)
        self.assertTrue(answer["ok"], answer)
        project = self.call("get_project", project_id=self.public.id)["project"]
        self.assertTrue(project["is_new_plan_mode"])
        self.assertEqual([entry["title"] for entry in project["mini_projects"]], ["Research", "Prototype"])
        self.assertEqual(project["mini_projects"][0]["sessions_needed"], 1)
        self.assertEqual(project["mini_projects"][0]["sessions_done"], 0)
        self.assertIsNone(project["mini_projects"][0]["deadline"])

    def test_off_mode_lists_no_mini_projects(self):
        self.assertNotIn("mini_projects", self.call("get_project", project_id=self.public.id)["project"])

    def test_update_mini_project_sets_deadline_and_sessions(self):
        self.call("update_project", project_id=self.public.id, is_new_plan_mode=True)
        first = self.minis()[0]
        day = (today_local() + timedelta(days=5)).isoformat()
        answer = self.call(
            "update_mini_project", project_id=self.public.id, mini_project_id=first["id"],
            deadline=day, sessions_needed=3,
        )
        self.assertTrue(answer["ok"], answer)
        first = self.minis()[0]
        self.assertEqual((first["deadline"], first["sessions_needed"], first["sessions_done"]), (day, 3, 0))
        # Sessions done count themselves; the tool offers no way to set them.
        schema = next(entry for entry in tools.definitions() if entry["name"] == "update_mini_project")
        self.assertNotIn("sessions_done", schema["inputSchema"]["properties"])

        self.call("update_mini_project", project_id=self.public.id, mini_project_id=first["id"], deadline=None)
        self.assertIsNone(self.minis()[0]["deadline"])
        bad = self.call("update_mini_project", project_id=self.public.id, mini_project_id=first["id"], sessions_needed=-1)
        self.assertFalse(bad["ok"])

    def test_a_done_session_counts_towards_the_first_unfinished_mini_project(self):
        self.call("update_project", project_id=self.public.id, is_new_plan_mode=True)
        today = today_local()
        self.call("book_session", project_id=self.public.id, date=today.isoformat(), slot="B")
        self.call("set_session_state", date=today.isoformat(), slot="B", state="done")
        self.assertEqual([entry["sessions_done"] for entry in self.minis()], [1, 0])

        # The first one has what it needs, so the next session goes to the second.
        yesterday = today - timedelta(days=1)
        db.session.add(ProjectDaySlot(user_id=self.user.id, project_id=self.public.id, slot_date=yesterday, slot="A"))
        db.session.commit()
        answer = self.call("set_session_state", date=yesterday.isoformat(), slot="A", state="done")
        self.assertTrue(answer["ok"], answer)
        self.assertEqual([entry["sessions_done"] for entry in self.minis()], [1, 1])

        # Reopening takes it back from the one it counted towards.
        self.call("set_session_state", date=today.isoformat(), slot="B", state="open")
        self.assertEqual([entry["sessions_done"] for entry in self.minis()], [0, 1])

    def test_renaming_or_moving_a_section_keeps_its_mini_project(self):
        self.call("update_project", project_id=self.public.id, is_new_plan_mode=True)
        research = self.minis()[0]
        self.call("update_mini_project", project_id=self.public.id, mini_project_id=research["id"], sessions_needed=4)

        self.call("update_project", project_id=self.public.id, plan=self.PLAN.replace("# Research", "# Reading"))
        self.assertEqual(self.minis()[0]["id"], research["id"])
        self.assertEqual(self.minis()[0]["title"], "Reading")

        moved = "# Prototype\n- [ ] build\n\n# Reading\n- [ ] read\n\n# Ideas\n- dark mode"
        self.call("update_project", project_id=self.public.id, plan=moved)
        by_title = {entry["title"]: entry for entry in self.minis()}
        self.assertEqual(by_title["Reading"]["id"], research["id"])
        self.assertEqual(by_title["Reading"]["sessions_needed"], 4)

    def test_switching_off_hands_the_nearest_deadline_to_the_project(self):
        self.call("update_project", project_id=self.public.id, is_new_plan_mode=True)
        first, second = self.minis()
        near = today_local() + timedelta(days=3)
        far = today_local() + timedelta(days=9)
        self.call("update_mini_project", project_id=self.public.id, mini_project_id=first["id"], deadline=far.isoformat())
        self.call("update_mini_project", project_id=self.public.id, mini_project_id=second["id"], deadline=near.isoformat())
        booked = self.call("book_session", project_id=self.public.id, date=today_local().isoformat(), slot="B")
        self.assertTrue(booked["ok"], booked)

        self.call("update_project", project_id=self.public.id, is_new_plan_mode=False)
        project = self.call("get_project", project_id=self.public.id)["project"]
        self.assertFalse(project["is_new_plan_mode"])
        self.assertEqual(project["deadline"]["date"], near.isoformat())
        self.assertEqual(project["plan"], self.PLAN)
        self.assertEqual(len(project["planned_sessions"]), 1)
        self.assertEqual(ProjectMiniProject.query.count(), 0)

    def test_a_private_projects_mini_project_titles_stay_hidden(self):
        self.private.long_goal = f"# {SECRET} one\n- x\n\n# {SECRET} two\n- y"
        db.session.commit()
        answer = self.call("update_project", project_id=self.private.id, is_new_plan_mode=True)
        self.assertTrue(answer["ok"], answer)
        minis = self.minis(self.private)
        self.assertEqual(len(minis), 1)
        self.assertEqual(minis[0]["title"], tools.PRIVATE)
        # Its deadline and sessions are planning, so those can still be set.
        changed = self.call("update_mini_project", project_id=self.private.id, mini_project_id=minis[0]["id"], sessions_needed=2)
        self.assertTrue(changed["ok"], changed)
        self.assertNoSecretLeaked()


class NewPlanModePageTests(McpTestCase):
    def test_settings_switch_and_mini_project_endpoint(self):
        self.public.long_goal = "# One\n- a\n\n# Two\n- b"
        db.session.commit()
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
            session["_fresh"] = True
        response = self.client.post(
            f"/projects/{self.public.id}/edit",
            data={"title": self.public.title, "short_goal": "", "long_goal": self.public.long_goal, "is_new_plan_mode": "true"},
            headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        minis = response.get_json()["project"]["mini_projects"]
        self.assertEqual([entry["title"] for entry in minis], ["One"])

        response = self.client.post(
            f"/projects/{self.public.id}/mini-projects/{minis[0]['id']}",
            data={"sessions_needed": "3", "deadline": (today_local() + timedelta(days=2)).isoformat()},
            headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        entry = response.get_json()["mini_projects"][0]
        self.assertEqual((entry["sessions_needed"], entry["deadline_days"]), (3, 2))

        page = self.client.get(f"/projects/{self.public.id}")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"projectNewPlanMode", page.data)


class MiniProjectDeadlineYearTests(McpTestCase):
    def test_a_half_typed_year_is_refused(self):
        self.public.long_goal = "# One\n- a\n\n# Two\n- b"
        db.session.commit()
        self.call("update_project", project_id=self.public.id, is_new_plan_mode=True)
        mini = self.call("get_project", project_id=self.public.id)["project"]["mini_projects"][0]
        answer = self.call("update_mini_project", project_id=self.public.id, mini_project_id=mini["id"], deadline="0002-12-20")
        self.assertFalse(answer["ok"])


class MiniProjectPlanningTests(McpTestCase):
    PLAN = "# Research\n- [ ] read\n\n# Prototype\n- [ ] build\n\n# Ideas\n- dark mode"

    def setUp(self):
        super().setUp()
        self.public.long_goal = self.PLAN
        db.session.commit()
        self.call("update_project", project_id=self.public.id, is_new_plan_mode=True)
        self.research, self.prototype = self.minis()

    def minis(self):
        return self.call("get_project", project_id=self.public.id)["project"]["mini_projects"]

    def test_a_session_booked_for_a_mini_project_is_named_after_it_and_counts_for_it(self):
        today = today_local()
        booked = self.call(
            "book_session", project_id=self.public.id, date=today.isoformat(), slot="B",
            mini_project_id=self.prototype["id"],
        )
        self.assertTrue(booked["ok"], booked)
        block = self.call("get_schedule", start_date=today.isoformat(), end_date=today.isoformat())["days"][0]["blocks"][1]
        self.assertEqual(block["session"]["step"], "Prototype")
        self.assertEqual(block["session"]["mini_project_id"], self.prototype["id"])

        # Booked for it, it is planned: done / planned / needed reads 0 / 1 / 1.
        prototype = self.minis()[1]
        self.assertEqual((prototype["sessions_done"], prototype["sessions_planned"]), (0, 1))
        self.assertEqual(self.minis()[0]["sessions_planned"], 0)

        # Done, it counts for Prototype - not for Research, which still needs one.
        self.call("set_session_state", date=today.isoformat(), slot="B", state="done")
        research, prototype = self.minis()
        self.assertEqual((research["sessions_done"], prototype["sessions_done"]), (0, 1))
        self.assertEqual(prototype["sessions_planned"], 1)
        self.assertEqual(prototype["sessions"][0]["state"], "done")

        # Reopened, it is still planned for Prototype.
        self.call("set_session_state", date=today.isoformat(), slot="B", state="open")
        prototype = self.minis()[1]
        self.assertEqual(prototype["sessions_done"], 0)
        self.assertEqual(prototype["sessions"][0]["state"], "planned")

    def test_the_one_a_day_rule_is_the_projects(self):
        today = today_local().isoformat()
        first = self.call("book_session", project_id=self.public.id, date=today, slot="B", mini_project_id=self.research["id"])
        self.assertTrue(first["ok"], first)
        second = self.call("book_session", project_id=self.public.id, date=today, slot="C", mini_project_id=self.prototype["id"])
        self.assertFalse(second["ok"])

    def test_a_mini_project_of_another_project_is_refused(self):
        answer = self.call(
            "book_session", project_id=self.private.id, date=(today_local() + timedelta(days=5)).isoformat(),
            slot="C", mini_project_id=self.research["id"],
        )
        self.assertFalse(answer["ok"])

    def test_the_picker_offers_every_mini_project_after_its_project(self):
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
            session["_fresh"] = True
        day = (today_local() + timedelta(days=4)).isoformat()
        rows = self.client.get(f"/projects/schedule/candidates?date={day}&slot=A").get_json()["projects"]
        mine = [(row["title"], row.get("mini_title")) for row in rows if row["id"] == self.public.id]
        self.assertEqual(mine, [("Public project", None), ("Public project", "Research"), ("Public project", "Prototype")])

    def test_turning_the_mode_off_keeps_the_sessions_for_the_project(self):
        day = (today_local() + timedelta(days=3)).isoformat()
        self.call("book_session", project_id=self.public.id, date=day, slot="A", mini_project_id=self.research["id"])
        self.call("update_project", project_id=self.public.id, is_new_plan_mode=False)
        booking = ProjectDaySlot.query.filter_by(project_id=self.public.id).one()
        self.assertIsNone(booking.planned_mini_project_id)

    def test_a_private_mini_project_step_stays_hidden(self):
        self.private.long_goal = f"# {SECRET} one\n- x\n\n# {SECRET} two\n- y"
        db.session.commit()
        self.call("update_project", project_id=self.private.id, is_new_plan_mode=True)
        mini = self.call("get_project", project_id=self.private.id)["project"]["mini_projects"][0]
        day = today_local() + timedelta(days=6)
        booked = self.call("book_session", project_id=self.private.id, date=day.isoformat(), slot="C", mini_project_id=mini["id"])
        self.assertTrue(booked["ok"], booked)
        self.call("get_schedule", start_date=day.isoformat(), end_date=day.isoformat())
        self.assertNoSecretLeaked()


class ReservedSessionTests(McpTestCase):
    """New plan mode: a session booked for no mini-project is a reserved one."""

    def setUp(self):
        super().setUp()
        self.public.long_goal = MiniProjectPlanningTests.PLAN
        db.session.commit()
        self.call("update_project", project_id=self.public.id, is_new_plan_mode=True)
        self.research, self.prototype = self.call("get_project", project_id=self.public.id)["project"]["mini_projects"]

    def login(self):
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
            session["_fresh"] = True

    def test_a_session_of_the_whole_project_is_reserved_and_can_be_assigned(self):
        day = (today_local() + timedelta(days=2)).isoformat()
        booked = self.call("book_session", project_id=self.public.id, date=day, slot="A")
        self.assertTrue(booked["ok"], booked)

        project = self.call("get_project", project_id=self.public.id)["project"]
        self.assertEqual([entry["date"] for entry in project["reserved_sessions"]], [day])
        self.assertTrue(project["planned_sessions"][0]["is_reserved"])
        block = self.call("get_schedule", start_date=day, end_date=day)["days"][0]["blocks"][0]
        self.assertTrue(block["session"]["is_reserved"])

        # Given to Prototype it is no longer reserved, and counts as planned for it.
        given = self.call("assign_session", date=day, slot="A", mini_project_id=self.prototype["id"])
        self.assertTrue(given["ok"], given)
        project = self.call("get_project", project_id=self.public.id)["project"]
        self.assertEqual(project["reserved_sessions"], [])
        self.assertEqual(project["mini_projects"][1]["sessions_planned"], 1)
        block = self.call("get_schedule", start_date=day, end_date=day)["days"][0]["blocks"][0]
        self.assertNotIn("is_reserved", block["session"])
        self.assertEqual(block["session"]["mini_project_id"], self.prototype["id"])

        # Taken back, it is reserved again.
        back = self.call("assign_session", date=day, slot="A", mini_project_id=None)
        self.assertTrue(back["ok"], back)
        project = self.call("get_project", project_id=self.public.id)["project"]
        self.assertEqual(len(project["reserved_sessions"]), 1)
        self.assertEqual(project["mini_projects"][1]["sessions_planned"], 0)

    def test_assigning_is_refused_outside_new_plan_mode_and_for_ended_sessions(self):
        day = (today_local() + timedelta(days=2)).isoformat()
        self.call("book_session", project_id=self.private.id, date=day, slot="C")
        refused = self.call("assign_session", date=day, slot="C", mini_project_id=self.research["id"])
        self.assertFalse(refused["ok"])

        today = today_local().isoformat()
        self.call("book_session", project_id=self.public.id, date=today, slot="B")
        self.call("set_session_state", date=today, slot="B", state="done")
        refused = self.call("assign_session", date=today, slot="B", mini_project_id=self.research["id"])
        self.assertFalse(refused["ok"])
        empty = self.call("assign_session", date=day, slot="B", mini_project_id=self.research["id"])
        self.assertFalse(empty["ok"])

    def test_the_planner_lists_reserved_sessions_for_a_mini_project(self):
        self.login()
        day = (today_local() + timedelta(days=3)).isoformat()
        self.call("book_session", project_id=self.public.id, date=day, slot="B")
        start = today_local().isoformat()
        window = self.client.get(
            f"/projects/{self.public.id}/schedule-window?mini_project_id={self.research['id']}&start={start}&days=28"
        ).get_json()
        self.assertEqual(len(window["days"]), 28)
        self.assertEqual([entry["date"] for entry in window["reserved"]], [day])
        self.assertEqual(window["summary"], {"done": 0, "planned": 0, "needed": 1})
        cell = next(entry for entry in window["days"] if entry["date"] == day)["slots"][1]
        self.assertTrue(cell["is_this_project"] and cell["is_reserved"])

        answer = self.client.post(
            "/projects/schedule/session-mini-project",
            json={"date": day, "slot": "B", "assign": self.research["id"], "project_id": self.public.id,
                  "mini_project_id": self.research["id"], "window_start": start, "window_days": 28},
        ).get_json()
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["reserved"], [])
        self.assertEqual(answer["summary"]["planned"], 1)

    def test_the_slot_picker_gives_each_row_its_sessions_and_deadline(self):
        self.login()
        booked_day = (today_local() + timedelta(days=1)).isoformat()
        self.call("book_session", project_id=self.public.id, date=booked_day, slot="A")
        deadline = (today_local() + timedelta(days=9)).isoformat()
        self.call("update_mini_project", project_id=self.public.id, mini_project_id=self.research["id"], deadline=deadline)
        day = (today_local() + timedelta(days=4)).isoformat()
        rows = self.client.get(f"/projects/schedule/candidates?date={day}&slot=A").get_json()["projects"]
        project = next(row for row in rows if row["id"] == self.public.id and not row.get("mini_project_id"))
        self.assertTrue(project["is_reserving"])
        self.assertEqual(project["sessions"], [{"date": booked_day, "slot": "A", "state": "planned", "is_reserved": True}])
        research = next(row for row in rows if row.get("mini_project_id") == self.research["id"])
        self.assertEqual(research["deadline"], deadline)
        self.assertEqual(research["reserved_count"], 1)

    def test_a_private_reserved_session_stays_private(self):
        self.private.long_goal = f"# {SECRET} one\n- x\n\n# {SECRET} two\n- y"
        db.session.commit()
        self.call("update_project", project_id=self.private.id, is_new_plan_mode=True)
        day = (today_local() + timedelta(days=6)).isoformat()
        self.call("book_session", project_id=self.private.id, date=day, slot="C")
        mini = self.call("get_project", project_id=self.private.id)["project"]["mini_projects"][0]
        given = self.call("assign_session", date=day, slot="C", mini_project_id=mini["id"])
        self.assertTrue(given["ok"], given)
        self.call("get_schedule", start_date=day, end_date=day)
        self.assertNoSecretLeaked()


class BlockOptionsMiniProjectTests(McpTestCase):
    def test_block_options_offers_each_mini_project_with_its_id(self):
        self.public.long_goal = "# Research\n- a\n\n# Ideas\n- b"
        self.private.long_goal = f"# {SECRET} one\n- x\n\n# {SECRET} two\n- y"
        # A project waiting for another is not offered at all; this one has to be.
        self.private.waiting_for_project_id = None
        db.session.commit()
        self.call("update_project", project_id=self.public.id, is_new_plan_mode=True)
        self.call("update_project", project_id=self.private.id, is_new_plan_mode=True)
        day = (today_local() + timedelta(days=4)).isoformat()
        options = self.call("block_options", date=day, slot="A")["options"]
        public = [option for option in options if option["id"] == self.public.id]
        self.assertEqual(len(public), 2)
        self.assertNotIn("mini_project_id", public[0])
        self.assertEqual(public[1]["step"], "Research")
        mini_id = public[1]["mini_project_id"]
        booked = self.call("book_session", project_id=self.public.id, date=day, slot="A", mini_project_id=mini_id)
        self.assertTrue(booked["ok"], booked)
        private = [option for option in options if option["id"] == self.private.id]
        self.assertEqual(private[1]["step"], tools.PRIVATE)
        self.assertNoSecretLeaked()


class NotScheduledMiniProjectTests(McpTestCase):
    def test_mini_projects_short_of_planned_sessions_are_listed(self):
        self.public.long_goal = "# Research\n- a\n\n# Prototype\n- b\n\n# Ideas\n- c"
        self.private.long_goal = f"# {SECRET} one\n- x\n\n# {SECRET} two\n- y"
        self.private.waiting_for_project_id = None
        db.session.commit()
        self.call("update_project", project_id=self.public.id, is_new_plan_mode=True)
        self.call("update_project", project_id=self.private.id, is_new_plan_mode=True)
        research, prototype = self.call("get_project", project_id=self.public.id)["project"]["mini_projects"]
        self.call("update_mini_project", project_id=self.public.id, mini_project_id=research["id"], sessions_needed=2)

        listed = {entry["mini_project_id"]: entry for entry in self.call("get_today")["mini_projects_to_plan"]}
        self.assertEqual(listed[research["id"]]["missing"], 2)
        self.assertEqual(listed[prototype["id"]]["missing"], 1)

        # One session booked for Prototype covers what it needs, so it leaves the list.
        day = (today_local() + timedelta(days=3)).isoformat()
        self.call("book_session", project_id=self.public.id, date=day, slot="A", mini_project_id=prototype["id"])
        listed = {entry["mini_project_id"]: entry for entry in self.call("get_today")["mini_projects_to_plan"]}
        self.assertNotIn(prototype["id"], listed)
        self.assertEqual(listed[research["id"]]["missing"], 2)
        self.assertNoSecretLeaked()

    def test_the_home_page_lists_them_with_a_plan_button(self):
        self.public.long_goal = "# Research\n- a\n\n# Ideas\n- c"
        db.session.commit()
        self.call("update_project", project_id=self.public.id, is_new_plan_mode=True)
        mini = self.call("get_project", project_id=self.public.id)["project"]["mini_projects"][0]
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
            session["_fresh"] = True
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn(f'data-mini-project-id="{mini["id"]}"', page)
        self.assertIn("1 more to plan", page)


class MiniProjectArchiveTests(McpTestCase):
    PLAN = "Intro line\n\n# Research\n- [ ] read\n\n# Prototype\n- [ ] build\n\n# Ideas\n- dark mode"

    def setUp(self):
        super().setUp()
        self.public.long_goal = self.PLAN
        db.session.commit()
        self.call("update_project", project_id=self.public.id, is_new_plan_mode=True)
        self.research, self.prototype = self.minis()

    def minis(self, project=None):
        return self.call("get_project", project_id=(project or self.public).id)["project"]["mini_projects"]

    def book(self, mini, days=0, slot="B", project=None):
        day = (today_local() + timedelta(days=days)).isoformat()
        answer = self.call(
            "book_session", project_id=(project or self.public).id, date=day, slot=slot, mini_project_id=mini["id"]
        )
        self.assertTrue(answer["ok"], answer)
        return day

    def test_the_last_planned_session_done_offers_archiving_its_mini_project(self):
        day = self.book(self.research)
        done = self.call("set_session_state", date=day, slot="B", state="done")
        self.assertTrue(done["ok"], done)
        offer = done["archive_offer"]
        self.assertEqual((offer["mini_project_id"], offer["title"]), (self.research["id"], "Research"))
        self.assertEqual((offer["sessions_done"], offer["sessions_needed"]), (1, 1))

        archived = self.call("archive_mini_project", project_id=self.public.id, mini_project_id=self.research["id"])
        self.assertTrue(archived["ok"], archived)
        self.assertEqual([entry["title"] for entry in archived["mini_projects"]], ["Prototype"])
        project = self.call("get_project", project_id=self.public.id)["project"]
        self.assertIn("# Research", project["archived_plan"])
        self.assertNotIn("# Research", project["plan"])
        # The session stays, for the whole project.
        booking = ProjectDaySlot.query.filter_by(project_id=self.public.id).one()
        self.assertTrue(booking.is_done)
        self.assertIsNone(booking.planned_mini_project_id)

    def test_no_offer_while_a_session_is_still_planned_or_too_few_were(self):
        day = self.book(self.research)
        self.book(self.research, days=2, slot="A")
        self.assertNotIn("archive_offer", self.call("set_session_state", date=day, slot="B", state="done"))

        self.call("set_session_state", date=day, slot="B", state="open")
        self.call("update_mini_project", project_id=self.public.id, mini_project_id=self.prototype["id"], sessions_needed=3)
        ProjectDaySlot.query.filter_by(project_id=self.public.id).delete()
        db.session.commit()
        day = self.book(self.prototype)
        self.assertNotIn("archive_offer", self.call("set_session_state", date=day, slot="B", state="done"))

    def test_a_restored_section_comes_back_at_the_top_of_the_plan(self):
        self.call("archive_mini_project", project_id=self.public.id, mini_project_id=self.prototype["id"])
        restored = self.call("restore_plan_section", project_id=self.public.id, section_index=0)
        self.assertTrue(restored["ok"], restored)
        self.assertEqual([entry["title"] for entry in restored["mini_projects"]], ["Prototype", "Research"])
        plan = self.call("get_project", project_id=self.public.id)["project"]["plan"]
        self.assertTrue(plan.startswith("Intro line\n\n# Prototype"), plan)
        self.assertTrue(plan.rstrip().endswith("- dark mode"), plan)

    def test_a_private_offer_hides_its_title_and_archiving_is_refused(self):
        self.private.long_goal = f"# {SECRET} one\n- x\n\n# {SECRET} two\n- y"
        db.session.commit()
        self.call("update_project", project_id=self.private.id, is_new_plan_mode=True)
        mini = self.minis(self.private)[0]
        ProjectDaySlot.query.filter_by(project_id=self.private.id).delete()
        db.session.commit()
        day = self.book(mini, slot="C", project=self.private)
        done = self.call("set_session_state", date=day, slot="C", state="done")
        self.assertEqual(done["archive_offer"]["title"], tools.PRIVATE)
        refused = self.call("archive_mini_project", project_id=self.private.id, mini_project_id=mini["id"])
        self.assertFalse(refused["ok"])
        self.assertFalse(self.call("restore_plan_section", project_id=self.private.id, section_index=0)["ok"])
        self.assertNoSecretLeaked()

    def test_the_project_page_done_button_gets_the_offer(self):
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
            session["_fresh"] = True
        self.book(self.research)
        response = self.client.post(
            f"/projects/{self.public.id}/session-done",
            json={"done": 1, "skip_next": 1},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        offer = response.get_json()["archive_offer"]
        self.assertEqual(offer["mini_project_id"], self.research["id"])
        archived = self.client.post(
            f"/projects/{self.public.id}/archive-section",
            json={"mini_project_id": self.research["id"]},
            headers={"X-Requested-With": "XMLHttpRequest"},
        ).get_json()
        self.assertTrue(archived["ok"], archived)
        self.assertEqual([entry["title"] for entry in archived["project"]["mini_projects"]], ["Prototype"])


class MatterTests(McpTestCase):
    """Matters over MCP: the status rule, the chain, and that they stay out of the projects."""

    def matter(self, **fields):
        return self.call("create_matter", **{"title": "Renew passport", **fields})["matter"]

    def test_a_new_matter_needs_attention_and_is_listed_in_get_today(self):
        matter = self.matter(sessions_needed=2, done_when="Passport collected")
        self.assertEqual((matter["status"], matter["sessions_planned"], matter["sessions_needed"]), ("attention", 0, 2))
        today = self.call("get_today")
        self.assertEqual([entry["id"] for entry in today["matters_needing_attention"]], [matter["id"]])
        # Matters are not projects: not in list_projects, not in Not scheduled.
        self.assertNotIn(matter["id"], [entry["id"] for entry in today["not_planned"]])
        self.assertNotIn(matter["id"], [entry["id"] for entry in self.call("list_projects")["projects"]])
        self.assertEqual(self.call("get_matter", matter_id=matter["id"])["matter"]["done_when"], "Passport collected")

    def test_enough_sessions_planned_makes_it_ok(self):
        matter = self.matter(sessions_needed=2)
        day = today_local() + timedelta(days=3)
        for offset, slot in ((0, "C"), (1, "C")):
            booked = self.call(
                "book_session", project_id=matter["id"], date=(day + timedelta(days=offset)).isoformat(), slot=slot
            )
            self.assertTrue(booked["ok"], booked)
        listed = self.call("list_matters")["matters"]
        self.assertEqual(listed[0]["status"], "ok")
        self.assertEqual(listed[0]["sessions_planned"], 2)
        self.assertEqual(len(self.call("get_matter", matter_id=matter["id"])["matter"]["planned_sessions"]), 2)

    def test_a_done_session_counts_and_a_missed_one_does_not(self):
        matter = self.matter(sessions_needed=2)
        today = today_local()
        db.session.add_all(
            [
                ProjectDaySlot(user_id=self.user.id, project_id=matter["id"], slot_date=today - timedelta(days=2), slot="A", is_done=True),
                ProjectDaySlot(user_id=self.user.id, project_id=matter["id"], slot_date=today - timedelta(days=1), slot="A"),
            ]
        )
        db.session.commit()
        state = self.call("get_matter", matter_id=matter["id"])["matter"]
        self.assertEqual((state["sessions_done"], state["sessions_planned"], state["status"]), (1, 1, "attention"))

    def test_the_not_scheduled_widget_can_be_switched_off(self):
        def widget():
            with self.client.session_transaction() as session:
                session["_user_id"] = self.user.get_id()
                session["_fresh"] = True
            home = self.client.get("/").get_data(as_text=True)
            return home[home.index("data-not-scheduled ") :].split(">", 1)[0]

        self.assertFalse(self.call("get_today")["is_not_scheduled_hidden"])
        self.assertNotIn("hidden", widget())
        self.assertTrue(self.call("update_settings", is_not_scheduled_hidden=True)["ok"])
        self.assertTrue(self.call("get_today")["is_not_scheduled_hidden"])
        self.assertIn("hidden", widget())
        # The app's own switch, and what it refuses.
        self.assertEqual(self.client.post("/settings/not-scheduled", json={"hidden": "no"}).status_code, 400)
        self.assertTrue(self.client.post("/settings/not-scheduled", json={"hidden": False}).get_json()["ok"])
        self.assertFalse(self.call("get_today")["is_not_scheduled_hidden"])
        self.assertNotIn("hidden", widget())

    def test_past_sessions_say_which_were_done_failed_or_missed(self):
        matter = self.matter(sessions_needed=3)
        today = today_local()
        for days_ago, fields in ((3, {"is_done": True}), (2, {"is_failed": True}), (1, {}), (0, {})):
            day = today - timedelta(days=days_ago)
            db.session.add(ProjectDaySlot(user_id=self.user.id, project_id=matter["id"], slot_date=day, slot="B", **fields))
        db.session.commit()
        state = self.call("get_matter", matter_id=matter["id"])["matter"]
        self.assertEqual([entry["state"] for entry in state["past_sessions"]], ["missed", "failed", "done"])
        self.assertEqual([entry["date"] for entry in state["planned_sessions"]], [today.isoformat()])
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
            session["_fresh"] = True
        page = self.client.get(f"/matters/{matter['id']}").get_data(as_text=True)
        for name in ("done", "failed", "missed"):
            self.assertEqual(page.count(f"matter-session-row is-{name}"), 1, name)

    def test_postponed_to_a_later_day_is_ok_until_then(self):
        matter = self.matter()
        refused = self.call("update_matter", matter_id=matter["id"], postponed_until=today_local().isoformat())
        self.assertFalse(refused["ok"])
        later = (today_local() + timedelta(days=4)).isoformat()
        updated = self.call("update_matter", matter_id=matter["id"], postponed_until=later)["matter"]
        self.assertEqual((updated["status"], updated["postponed_until"]), ("ok", later))
        self.assertEqual(self.call("get_today")["matters_needing_attention"], [])
        self.assertTrue(updated["is_postponed"])
        cleared = self.call("update_matter", matter_id=matter["id"], postponed_until=None)["matter"]
        self.assertEqual(cleared["status"], "attention")
        self.assertFalse(cleared["is_postponed"])

    def test_the_third_postponement_suggests_closing_it(self):
        matter = self.matter()
        self.assertEqual((matter["postpone_count"], matter["suggests_close"]), (0, False))

        def postpone(days):
            until = (today_local() + timedelta(days=days)).isoformat()
            return self.call("update_matter", matter_id=matter["id"], postponed_until=until)["matter"]

        self.assertEqual(postpone(4)["postpone_count"], 1)
        self.assertEqual(postpone(6)["postpone_count"], 2)
        # Pulling it to an earlier day, or clearing it, is not putting it off.
        self.assertEqual(postpone(5)["postpone_count"], 2)
        cleared = self.call("update_matter", matter_id=matter["id"], postponed_until=None)["matter"]
        self.assertEqual((cleared["postpone_count"], cleared["suggests_close"]), (2, False))
        third = postpone(8)
        self.assertEqual((third["postpone_count"], third["suggests_close"]), (3, True))
        self.assertTrue(self.call("list_matters")["matters"][0]["suggests_close"])
        # A done matter is closed: nothing to suggest.
        done = self.call("set_matter_done", matter_id=matter["id"], done=True)["matter"]
        self.assertFalse(done["suggests_close"])

    def test_the_close_badge_shows_on_the_matter_page_and_in_the_lists(self):
        matter = self.matter(title="Fix the bike")
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
            session["_fresh"] = True
        for days in (2, 3):
            self.client.post(f"/matters/{matter['id']}/postpone", data={"days": days})
        self.assertNotIn("matter-close-badge", self.client.get(f"/matters/{matter['id']}").get_data(as_text=True))
        self.client.post(f"/matters/{matter['id']}/postpone", data={"days": 4})
        self.assertEqual(self.call("get_matter", matter_id=matter["id"])["matter"]["postpone_count"], 3)
        detail = self.client.get(f"/matters/{matter['id']}").get_data(as_text=True)
        self.assertIn("matter-close-badge", detail)
        self.assertIn("Postponed <b>3 times</b>", detail)
        # Postponed, so it sits under Postponed on the Matters tab - with its badge.
        listed = self.client.get("/matters/").get_data(as_text=True)
        postponed = listed[listed.index('id="postponed"'):]
        self.assertIn("matter-close-badge", postponed)
        # Once it needs attention again, the attention list (Home, Needs attention) shows it too.
        self.client.post(f"/matters/{matter['id']}/postpone", data={"clear": "1"})
        home = self.client.get("/").get_data(as_text=True)
        self.assertIn("Fix the bike", home)
        self.assertIn("matter-close-badge", home)

    def test_home_creates_a_matter_and_keeps_the_inbox_button_in_its_section(self):
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
            session["_fresh"] = True
        InboxItem.query.delete()
        db.session.commit()
        home = self.client.get("/").get_data(as_text=True)
        # The inbox's button is on its widget, which is there with nothing in the inbox.
        self.assertIn('<div class="dashboard-section" data-inbox>', home)
        self.assertLess(home.index("data-new-matter-open"), home.index("data-inbox>"))
        self.assertLess(home.index("data-inbox>"), home.index("data-inbox-add"))
        self.assertIn('action="/matters/create"', home)
        self.client.post("/matters/create", data={"title": "Fix the bike"})
        self.assertIn("Fix the bike", [matter["title"] for matter in self.call("list_matters")["matters"]])

    def test_the_attention_list_draws_the_deadline_in_red(self):
        deadline = today_local() + timedelta(days=5)
        matter = self.matter(title="File the taxes", deadline=deadline.isoformat())
        note = self.call("get_matter", matter_id=matter["id"])["matter"]["notes"][0]
        self.assertTrue(note.startswith("deadline "), note)
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
            session["_fresh"] = True
        home = self.client.get("/").get_data(as_text=True)
        self.assertIn(f'<span class="is-deadline">{note}</span>', home)

    def test_needing_attention_is_sorted_by_deadline_everywhere(self):
        today = today_local()
        none = self.matter(title="A no deadline")
        later = self.matter(title="B later", deadline=(today + timedelta(days=11)).isoformat())
        sooner = self.matter(title="C sooner", deadline=today.isoformat())
        order = [sooner["id"], later["id"], none["id"]]
        listed = self.call("get_today")["matters_needing_attention"]
        self.assertEqual([entry["id"] for entry in listed], order)
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
            session["_fresh"] = True
        for url in ("/", "/matters/?view=attention"):
            page = self.client.get(url).get_data(as_text=True)
            positions = [page.index(f'href="/matters/{matter_id}"') for matter_id in order]
            self.assertEqual(positions, sorted(positions), url)

    def test_the_last_planned_session_done_asks_whether_the_matter_is_done(self):
        matter = self.matter(title="Fix the bike", sessions_needed=1)
        today, tomorrow = today_local(), today_local() + timedelta(days=1)
        self.assertTrue(self.call("book_session", project_id=matter["id"], date=today.isoformat(), slot="C")["ok"])
        self.assertTrue(self.call("book_session", project_id=matter["id"], date=tomorrow.isoformat(), slot="C")["ok"])
        # Another session is still booked after it: nothing to ask.
        result = self.call("set_session_state", date=today.isoformat(), slot="C", state="done")
        self.assertNotIn("matter_offer", result)
        self.call("set_session_state", date=today.isoformat(), slot="C", state="open")
        self.call("clear_block", date=tomorrow.isoformat(), slot="C")
        # The last one: the matter done, more sessions, or neither - and no "plan the next one".
        result = self.call("set_session_state", date=today.isoformat(), slot="C", state="done")
        offer = result["matter_offer"]
        self.assertEqual(
            (offer["matter_id"], offer["sessions_done"], offer["sessions_needed"], offer["enough"]),
            (matter["id"], 1, 1, True),
        )
        self.assertIn("set_matter_done", offer["note"])
        self.assertNotIn("url", offer)
        self.assertNotIn("warning", result)
        # A project's session never asks this.
        project = self.call("create_project", title="Guitar")["project"]
        self.call("book_session", project_id=project["id"], date=today.isoformat(), slot="A")
        self.assertNotIn("matter_offer", self.call("set_session_state", date=today.isoformat(), slot="A", state="done"))

    def test_the_matter_page_asks_before_ticking_its_last_session(self):
        matter = self.matter(title="Fix the bike", sessions_needed=2)
        today = today_local()
        self.call("book_session", project_id=matter["id"], date=today.isoformat(), slot="C")
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
            session["_fresh"] = True
        page = self.client.get(f"/matters/{matter['id']}").get_data(as_text=True)
        self.assertIn('data-matter-last-session="', page)
        # Booked again later: today's is not the last one.
        later = (today + timedelta(days=2)).isoformat()
        self.call("book_session", project_id=matter["id"], date=later, slot="C")
        self.assertNotIn('data-matter-last-session="', self.client.get(f"/matters/{matter['id']}").get_data(as_text=True))
        # "Plan more sessions" ticks the session and comes back with the planner open.
        answer = self.client.post(f"/matters/{matter['id']}/session-done", data={"done": "1", "then": "plan"})
        self.assertTrue(answer.headers["Location"].endswith(f"/matters/{matter['id']}?plan=1"))
        self.assertEqual(self.call("get_matter", matter_id=matter["id"])["matter"]["sessions_done"], 1)
        # "Matter done" from the schedule archive's window answers JSON.
        closed = self.client.post(f"/matters/{matter['id']}/done", headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertTrue(closed.get_json()["ok"])
        self.assertEqual(self.call("get_matter", matter_id=matter["id"])["matter"]["status"], "done")

    def test_waiting_for_an_open_matter_is_ok_and_for_a_done_one_is_not(self):
        photo = self.matter(title="Get new ID photo")
        passport = self.matter(waiting_for_matter_id=photo["id"])
        self.assertEqual(passport["status"], "ok")
        self.assertEqual(passport["waiting_for"]["id"], photo["id"])

        self.call("set_matter_done", matter_id=photo["id"], done=True)
        listed = {entry["id"]: entry for entry in self.call("list_matters", include_done=True)["matters"]}
        self.assertEqual(listed[photo["id"]]["status"], "done")
        self.assertEqual(listed[passport["id"]]["status"], "attention")
        # The chain keeps the done one, before.
        chain = self.call("get_matter", matter_id=passport["id"])["matter"]
        self.assertEqual([(entry["id"], entry["status"]) for entry in chain["chain_before"]], [(photo["id"], "done")])
        self.assertEqual(self.call("get_matter", matter_id=photo["id"])["matter"]["chain_after"][0]["id"], passport["id"])

        self.call("set_matter_done", matter_id=photo["id"], done=False)
        self.assertEqual(self.call("get_matter", matter_id=passport["id"])["matter"]["status"], "ok")

    def test_matters_never_wait_for_each_other_in_a_circle(self):
        first = self.matter(title="First")
        second = self.matter(title="Second", waiting_for_matter_id=first["id"])
        refused = self.call("update_matter", matter_id=first["id"], waiting_for_matter_id=second["id"])
        self.assertFalse(refused["ok"])
        self.assertFalse(self.call("update_matter", matter_id=first["id"], waiting_for_matter_id=first["id"])["ok"])
        # A project is not a matter to wait for.
        self.assertFalse(self.call("update_matter", matter_id=first["id"], waiting_for_matter_id=self.public.id)["ok"])

    def test_a_deadline_stays_when_a_session_after_it_is_done(self):
        matter = self.matter(deadline=today_local().isoformat())
        booked = self.call("book_session", project_id=matter["id"], date=today_local().isoformat(), slot="C")
        self.assertTrue(booked["ok"], booked)
        self.call("set_session_state", date=today_local().isoformat(), slot="C", state="done")
        self.assertEqual(self.call("get_matter", matter_id=matter["id"])["matter"]["deadline"], today_local().isoformat())

    def test_block_options_and_schedule_mark_a_matter(self):
        matter = self.matter()
        day = (today_local() + timedelta(days=5)).isoformat()
        options = self.call("block_options", date=day, slot="A")["options"]
        offered = next(entry for entry in options if entry["id"] == matter["id"])
        self.assertTrue(offered["is_matter"])
        self.call("book_session", project_id=matter["id"], date=day, slot="A")
        schedule = self.call("get_schedule", start_date=day, end_date=day)
        session = schedule["days"][0]["blocks"][0]["session"]
        self.assertTrue(session["is_matter"])
        self.assertEqual(session["step"], "Matter")

    def test_delete_matter_lets_the_waiting_ones_go(self):
        first = self.matter(title="First")
        second = self.matter(title="Second", waiting_for_matter_id=first["id"])
        self.assertTrue(self.call("delete_matter", matter_id=first["id"])["ok"])
        self.assertIsNone(self.call("get_matter", matter_id=second["id"])["matter"]["waiting_for"])
        self.assertFalse(self.call("get_matter", matter_id=first["id"])["ok"])

    def test_the_pages(self):
        matter = self.matter(title="Kitchen quotes", sessions_needed=2)
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
            session["_fresh"] = True
        home = self.client.get("/").get_data(as_text=True)
        self.assertIn("Matters needing attention", home)
        self.assertIn("Kitchen quotes", home)
        self.assertEqual(self.client.get(f"/matters/{matter['id']}").status_code, 200)
        # A link to it as a project lands on its own page.
        redirect = self.client.get(f"/projects/{matter['id']}")
        self.assertEqual(redirect.status_code, 302)
        self.assertIn(f"/matters/{matter['id']}", redirect.headers["Location"])
        for view in ("chains", "attention", "done"):
            self.assertEqual(self.client.get(f"/matters/?view={view}").status_code, 200)
        # Kept out of the project pages.
        projects = self.client.get("/projects/timeline-view").get_data(as_text=True)
        main = projects[projects.index("<main"):]
        self.assertNotIn("Kitchen quotes", main)

        saved = self.client.post(f"/matters/{matter['id']}/edit", json={"plan": "- [ ] ask three firms", "sessions_needed": 1})
        self.assertEqual(saved.status_code, 200, saved.get_data(as_text=True))
        self.client.post(f"/matters/{matter['id']}/postpone", data={"days": "3", "next": "home"})
        self.assertNotIn("Matters needing attention", self.client.get("/").get_data(as_text=True))
        self.client.post(f"/matters/{matter['id']}/done")
        self.assertIsNotNone(db.session.get(Project, matter["id"]).done_at)

    def test_the_matters_tab_sets_postponed_chains_aside(self):
        later = (today_local() + timedelta(days=10)).isoformat()
        alone = self.matter(title="Dentist crown", postponed_until=later)
        head = self.matter(title="Get new ID photo", postponed_until=later)
        self.matter(title="Renew passport", waiting_for_matter_id=head["id"])
        tax = self.matter(title="Tax return")
        self.matter(title="Pay the tax", waiting_for_matter_id=tax["id"], postponed_until=later)
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
            session["_fresh"] = True
        page = self.client.get("/matters/").get_data(as_text=True)
        self.assertIn('id="postponed"', page)
        self.assertIn("2 postponed", page)
        self.assertIn("1 waiting behind them", page)
        postponed = page[page.index('id="postponed"'):]
        chains = page[page.index("<main") : page.index('id="postponed"')]
        # On its own, or heading its chain: under Postponed, with what waits for it.
        for title in ("Dentist crown", "Get new ID photo", "Renew passport"):
            self.assertIn(title, postponed)
            self.assertNotIn(title, chains)
        self.assertIn("waits for it", postponed)
        # Further down a chain whose head is not postponed: stays in the diagram.
        self.assertIn("Pay the tax", chains)
        self.assertNotIn("Pay the tax", postponed)
        self.assertIn(f'/matters/{alone["id"]}/postpone', postponed)
        self.assertIn("Bring back now", postponed)

        self.client.post(f"/matters/{head['id']}/postpone", data={"clear": "1", "next": "matters"})
        self.assertIn("Renew passport", self.client.get("/matters/").get_data(as_text=True).split('id="postponed"')[0])
        self.client.post(f"/matters/{alone['id']}/postpone", data={"clear": "1", "next": "matters"})
        self.assertNotIn('id="postponed"', self.client.get("/matters/").get_data(as_text=True))

    def test_marking_a_matter_done_ticks_today_and_frees_later_blocks(self):
        matter = self.matter(title="Car insurance claim", sessions_needed=3)
        today = today_local()
        later = today + timedelta(days=3)
        for day, slot in ((today, "C"), (later, "C")):
            self.assertTrue(self.call("book_session", project_id=matter["id"], date=day.isoformat(), slot=slot)["ok"])

        done = self.call("set_matter_done", matter_id=matter["id"], done=True)
        self.assertIn("Today's session is ticked off", done["message"])
        self.assertIn("1 later session let go", done["message"])
        today_block = self.call("get_schedule", start_date=today.isoformat(), end_date=today.isoformat())
        session = next(block for block in today_block["days"][0]["blocks"] if block["slot"] == "C")["session"]
        self.assertTrue(session["is_done"])
        self.assertIsNone(
            ProjectDaySlot.query.filter_by(project_id=matter["id"], slot_date=later).first()
        )

        # The home page draws the block green, Done.
        with self.client.session_transaction() as web:
            web["_user_id"] = self.user.get_id()
            web["_fresh"] = True
        home = self.client.get("/").get_data(as_text=True)
        self.assertIn("slot-card-done", home)

        # Reopening leaves the sessions as they are.
        self.call("set_matter_done", matter_id=matter["id"], done=False)
        reopened = self.call("get_schedule", start_date=today.isoformat(), end_date=today.isoformat())
        block = next(block for block in reopened["days"][0]["blocks"] if block["slot"] == "C")
        self.assertTrue(block["session"]["is_done"])

    def test_the_matter_page_ticks_todays_session_without_closing_the_matter(self):
        matter = self.matter(title="Car insurance claim", sessions_needed=3)
        today = today_local()
        with self.client.session_transaction() as web:
            web["_user_id"] = self.user.get_id()
            web["_fresh"] = True
        page = self.client.get(f"/matters/{matter['id']}").get_data(as_text=True)
        self.assertIn("No session today", page)
        self.assertIn("Matter done", page)

        self.assertTrue(self.call("book_session", project_id=matter["id"], date=today.isoformat(), slot="C")["ok"])
        self.assertIn("Today's block C turns green", self.client.get(f"/matters/{matter['id']}").get_data(as_text=True))
        self.client.post(f"/matters/{matter['id']}/session-done", data={"done": "1"})
        booking = ProjectDaySlot.query.filter_by(project_id=matter["id"], slot_date=today).one()
        self.assertTrue(booking.is_done)
        self.assertIsNone(db.session.get(Project, matter["id"]).done_at)
        self.assertIn("slot-card-done", self.client.get("/").get_data(as_text=True))
        self.assertIn("✓ Today's session is done", self.client.get(f"/matters/{matter['id']}").get_data(as_text=True))

        self.client.post(f"/matters/{matter['id']}/session-done", data={"done": "0"})
        db.session.refresh(booking)
        self.assertFalse(booking.is_done)

    def test_matter_done_asks_first_which_sessions_change(self):
        matter = self.matter(title="Car insurance claim", sessions_needed=3)
        today = today_local()
        with self.client.session_transaction() as web:
            web["_user_id"] = self.user.get_id()
            web["_fresh"] = True
        # No sessions to change: no question.
        self.assertNotIn("matterDoneModal", self.client.get(f"/matters/{matter['id']}").get_data(as_text=True))

        later = today + timedelta(days=3)
        for day in (today, later):
            self.assertTrue(self.call("book_session", project_id=matter["id"], date=day.isoformat(), slot="C")["ok"])
        page = self.client.get(f"/matters/{matter['id']}").get_data(as_text=True)
        self.assertIn('id="matterDoneModal"', page)
        warning = page[page.index('id="matterDoneModal"'):]
        self.assertIn("Marked done", warning)
        self.assertIn("Deleted, blocks freed", warning)
        self.assertIn(f"{later.strftime('%a')} {later.day} {later.strftime('%b')}", warning)
