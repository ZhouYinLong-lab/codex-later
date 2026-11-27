from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from chat_catalog import group_chats
from scheduled_messages import add_message, messages


class ProjectsTest(unittest.TestCase):
    def test_assignments_follow_current_project_then_legacy_then_directory(self):
        projects = [{"id": "a", "name": "Main", "roots": [{"path": r"D:\Projects\Main"}]},
                    {"id": "b", "name": "Nested", "roots": [{"path": r"D:\Projects\Main\Nested"}]}]
        state = {
            "local-projects": {"old": {"id": "old", "name": "Original name", "rootPaths": [r"D:\Projects\Main"]}},
            "app-server-project-id-by-legacy-project-id-by-host": {"local": {"old": "a"}},
            "thread-project-assignments": {"worktree": {"projectKind": "local", "projectId": "old"},
                                           "assigned": {"projectKind": "local", "projectId": "old"}},
            "projectless-thread-ids": ["standalone"],
        }
        rows = [{"id": "assigned", "projectId": "b", "cwd": r"D:\Projects\Main"},
                {"id": "worktree", "cwd": r"D:\Worktrees\copy"},
                {"id": "standalone", "cwd": r"D:\Projects\Main"},
                {"id": "directory", "cwd": r"d:\projects\main\nested\notes"},
                {"id": "outside", "cwd": r"D:\Projects\Main-copy"}]
        names, chats = group_chats(rows, projects, state)
        self.assertEqual(names, {"a": "Main", "b": "Nested"})
        self.assertEqual({key: row["project_id"] for key, row in chats.items()},
                         {"assigned": "b", "worktree": "a", "standalone": None, "directory": "b", "outside": None})

    def test_legacy_projects_work_without_project_endpoint(self):
        state = {"local-projects": {"legacy-id": {"name": "Old project", "rootPaths": [r"C:\Repo"]}}}
        names, chats = group_chats([{"id": "chat", "cwd": r"C:\Repo\docs"}], [], state)
        self.assertEqual(names[chats["chat"]["project_id"]], "Old project")

    def test_previous_queue_upgrades_and_new_messages_store_the_project_name(self):
        with TemporaryDirectory() as folder:
            data = Path(folder)
            with closing(sqlite3.connect(data / "queue.sqlite3")) as db, db:
                db.execute("""CREATE TABLE scheduled_messages (
                    id INTEGER PRIMARY KEY, thread_id TEXT NOT NULL, title TEXT NOT NULL,
                    send_at INTEGER NOT NULL, prompt TEXT NOT NULL, sandbox TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'queued', retry_at INTEGER NOT NULL DEFAULT 0,
                    detail TEXT NOT NULL DEFAULT '')""")
                db.execute("INSERT INTO scheduled_messages(thread_id,title,send_at,prompt,sandbox) VALUES (?,?,?,?,?)",
                           ("old-thread", "old plan", 1, "old prompt", "read-only"))
            thread = {"id": str(uuid4()), "name": "new plan"}
            with patch("scheduled_messages.scheduler"):
                add_message(data, thread, datetime.now() + timedelta(hours=1),
                            "new prompt", False, project_name="My project", model="test-model", reasoning_effort="high")
            old, new = messages(data)
            self.assertEqual((old["state"], old["thread_id"], old["project_name"]), ("queued", "old-thread", ""))
            self.assertEqual(old["model"], "")
            self.assertEqual(old["reasoning_effort"], "")
            self.assertEqual((new["thread_id"], new["project_name"], new["model"], new["reasoning_effort"]),
                             (thread["id"], "My project", "test-model", "high"))


if __name__ == "__main__":
    unittest.main()
