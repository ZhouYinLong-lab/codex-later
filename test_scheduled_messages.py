"""Regression tests for scheduled dispatch. No Codex requests or Windows tasks."""

from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import scheduled_messages as scheduler


class DispatchTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        self.now = int(time())

    def enqueue(self, when, state="queued", model="", reasoning_effort=""):
        thread = str(uuid4())
        with closing(scheduler.message_db(self.data)) as db, db:
            row = db.execute("INSERT INTO scheduled_messages(thread_id,title,send_at,prompt,sandbox,state,model,reasoning_effort) "
                             "VALUES (?,?,?,?,?,?,?,?)",
                             (thread, "测试聊天", when, "测试消息", "read-only", state, model, reasoning_effort))
            return row.lastrowid, thread

    def state(self, job_id):
        return next(row for row in scheduler.messages(self.data) if row["id"] == job_id)["state"]

    def test_future_and_expired_never_dispatch(self):
        future, _ = self.enqueue(self.now + 3600)
        expired, _ = self.enqueue(self.now - scheduler.GRACE_SECONDS - 1)
        running, _ = self.enqueue(self.now - 5, state="running")
        cancelled, _ = self.enqueue(self.now - 5)
        scheduler.cancel_message(self.data, cancelled)
        with patch.object(scheduler, "find_codex") as lookup:
            scheduler.dispatch_due(self.data)
            lookup.assert_not_called()
        self.assertEqual(self.state(future), "queued")
        self.assertEqual(self.state(expired), "expired")
        self.assertEqual(self.state(running), "interrupted")
        self.assertEqual(self.state(cancelled), "cancelled")

    def test_limits_preserve_the_due_message(self):
        due, _ = self.enqueue(self.now - 5)
        with (patch.object(scheduler, "find_codex"), patch.object(scheduler, "app_server"),
              patch.object(scheduler, "require_chatgpt"),
              patch.object(scheduler, "quota_snapshot", return_value=([{"usedPercent": 100}], None)),
              patch.object(scheduler, "prepare_target") as lookup):
            scheduler.dispatch_due(self.data)
            lookup.assert_not_called()
        self.assertEqual(self.state(due), "queued")

    def test_busy_chat_does_not_block_next_due_chat(self):
        busy, _ = self.enqueue(self.now - 10)
        ready, target = self.enqueue(self.now - 5)

        def echo(codex, cwd, prompt, sandbox, folder, end, thread_id, model, reasoning_effort):
            self.assertEqual(thread_id, target)
            self.assertEqual(prompt, "测试消息")
            self.assertEqual(sandbox, "read-only")
            self.assertEqual(model, "")
            self.assertEqual(reasoning_effort, "")
            folder.mkdir(parents=True)
            event = {"type": "thread.started", "thread_id": thread_id}
            (folder / "events.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
            return "done", ""

        with (patch.object(scheduler, "find_codex"), patch.object(scheduler, "app_server"),
              patch.object(scheduler, "require_chatgpt"),
              patch.object(scheduler, "quota_snapshot", return_value=([{"usedPercent": 50}], None)),
              patch.object(scheduler, "prepare_target", side_effect=[("defer", "busy"), ("ready", self.data)]),
              patch.object(scheduler, "run_codex", side_effect=echo)):
            scheduler.dispatch_due(self.data)
        self.assertEqual(self.state(busy), "queued")
        self.assertEqual(self.state(ready), "done")

    def test_selected_settings_dispatch_only_when_supported(self):
        removed, _ = self.enqueue(self.now - 10, model="retired-model")
        unsupported, _ = self.enqueue(self.now - 8, model="test-model", reasoning_effort="ultra")
        ready, target = self.enqueue(self.now - 5, model="test-model", reasoning_effort="high")
        choices = {"test-model": scheduler.ModelChoice("Test", ("low", "high"))}
        with (patch.object(scheduler, "find_codex"), patch.object(scheduler, "app_server"),
              patch.object(scheduler, "require_chatgpt"),
              patch.object(scheduler, "quota_snapshot", return_value=([{"usedPercent": 50}], None)),
              patch.object(scheduler, "prepare_target", return_value=("ready", self.data)),
              patch.object(scheduler, "model_choices", return_value=choices) as catalog,
              patch.object(scheduler, "ran_in_chat", return_value=True),
              patch.object(scheduler, "run_codex", return_value=("done", "")) as run):
            scheduler.dispatch_due(self.data)
            catalog.assert_called_once()
            run.assert_called_once()
            self.assertEqual(run.call_args.kwargs, {"thread_id": target, "model": "test-model", "reasoning_effort": "high"})
        self.assertEqual(self.state(removed), "failed")
        self.assertEqual(self.state(unsupported), "failed")
        self.assertEqual(self.state(ready), "done")

    def test_target_mismatch_cannot_be_marked_done(self):
        job_id, _ = self.enqueue(self.now - 5)
        folder = scheduler.result_dir(self.data, job_id)
        folder.mkdir(parents=True)
        (folder / "events.jsonl").write_text('{"type":"thread.started","thread_id":"other"}\n', encoding="utf-8")
        with closing(scheduler.message_db(self.data)) as db:
            row = db.execute("SELECT * FROM scheduled_messages WHERE id=?", (job_id,)).fetchone()
            with patch.object(scheduler, "run_codex", return_value=("done", "")):
                scheduler.send_message(db, self.data, None, row, self.data)
        self.assertEqual(self.state(job_id), "interrupted")


class ModelOptionsTest(unittest.TestCase):
    def test_default_model_offers_the_common_efforts(self):
        choices = {"one": scheduler.ModelChoice("First", ("low", "medium", "ultra")),
                   "two": scheduler.ModelChoice("Second", ("low", "medium", "high"))}
        self.assertEqual(scheduler.reasoning_options(choices, ""), ("low", "medium"))
        self.assertEqual(scheduler.reasoning_options(choices, "one"), ("low", "medium", "ultra"))


if __name__ == "__main__":
    unittest.main()
