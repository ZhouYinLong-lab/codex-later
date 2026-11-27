"""Storage and Windows dispatcher for messages addressed to existing Codex chats."""

import argparse
from contextlib import closing, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from time import time
from uuid import UUID

from chat_catalog import desktop_state, group_chats
from night_queue import (DEFAULT_DATA, CodexRequestError, QueueError, app_server, apply_schedule, connect,
                         find_codex, limit_reached, quota_snapshot, require_chatgpt,
                         run_codex, runner_lock, schedule_action, schedule_config)


SCRIPT = Path(__file__).resolve()
SCHEDULER_FLAG = "--scheduler"
GRACE_SECONDS = 3600
RUN_MINUTES = 60
CHAT_SOURCES = ("vscode", "cli", "appServer", "exec")
OPERATION_ERRORS = (QueueError, OSError, sqlite3.Error, subprocess.TimeoutExpired)


@dataclass(frozen=True)
class ModelChoice:
    name: str
    efforts: tuple[str, ...]


def message_db(data):
    db = connect(data)
    db.execute("""CREATE TABLE IF NOT EXISTS scheduled_messages (
        id INTEGER PRIMARY KEY, thread_id TEXT NOT NULL, title TEXT NOT NULL,
        send_at INTEGER NOT NULL, prompt TEXT NOT NULL, sandbox TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'queued', retry_at INTEGER NOT NULL DEFAULT 0,
        detail TEXT NOT NULL DEFAULT '', project_name TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
        reasoning_effort TEXT NOT NULL DEFAULT '')""")
    added_columns = {"project_name", "model", "reasoning_effort"}
    column_query = "SELECT name FROM pragma_table_info('scheduled_messages')"
    if added_columns - {row[0] for row in db.execute(column_query)}:
        with db:
            db.execute("BEGIN IMMEDIATE")
            for column in sorted(added_columns - {row[0] for row in db.execute(column_query)}):
                db.execute(f"ALTER TABLE scheduled_messages ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
    return db


def scheduler(data, command):
    spec = schedule_config(command, data, "CodexScheduledMessages")
    if command == "install":
        worker_args = ["--data", str(data), "run"]
        if getattr(sys, "frozen", False):
            executable = Path(sys.executable)
            spec.update(python=str(executable), working_directory=str(executable.parent),
                        arguments=subprocess.list2cmdline([SCHEDULER_FLAG, *worker_args]))
        else:
            spec.update(schedule_action(SCRIPT, *worker_args))
        spec.update(timed=True, wake=False, minutes=RUN_MINUTES + 1)
    return apply_schedule(spec)


def chat_title(thread):
    title = " ".join((thread.get("name") or thread.get("preview") or "").split())
    return title[:180] or f"会话 {thread['id'][:8]}"


def supported(thread):
    return not thread.get("ephemeral") and thread.get("modelProvider") == "openai"


def paginated(request, method, params):
    cursor = None
    while True:
        page = request(method, dict(params, cursor=cursor, limit=100))
        yield from page["data"]
        next_cursor = page.get("nextCursor")
        if not next_cursor:
            return
        if next_cursor == cursor:
            raise QueueError("Codex 返回了重复的分页位置。请刷新重试。")
        cursor = next_cursor


def fetch_chat_catalog(data):
    data.mkdir(parents=True, exist_ok=True)
    with app_server(find_codex(), data, experimental=True) as request:
        require_chatgpt(request)
        try:
            projects = list(paginated(request, "project/list", {}))
        except CodexRequestError as exc:
            if exc.code != -32601:
                raise
            projects = []
        params = {"sortKey": "updated_at", "currentAccountOnly": True,
                  "modelProviders": ["openai"], "sourceKinds": CHAT_SOURCES}
        threads = [thread for thread in paginated(request, "thread/list", params) if supported(thread)]
    return group_chats(threads, projects, desktop_state())


def model_choices(request):
    params = {"includeHidden": False, "modelProvider": "openai"}
    choices = {}
    for row in paginated(request, "model/list", params):
        model = row.get("model")
        if model and not row.get("hidden"):
            efforts = tuple(dict.fromkeys(option["reasoningEffort"] for option in row.get("supportedReasoningEfforts", [])
                                         if option.get("reasoningEffort")))
            choices[model] = ModelChoice(row.get("displayName") or model, efforts)
    return choices


def reasoning_options(models, model):
    if model:
        choice = models.get(model)
        return choice.efforts if choice else ()
    if not models:
        return ()
    first, *others = (choice.efforts for choice in models.values())
    return tuple(effort for effort in first if all(effort in options for options in others))


def fetch_models(data):
    data.mkdir(parents=True, exist_ok=True)
    with app_server(find_codex(), data) as request:
        require_chatgpt(request)
        return model_choices(request)


def add_message(data, thread, send_at, prompt, writable, *, project_name="", model="", reasoning_effort=""):
    thread_id = str(UUID(thread["id"]))
    if not prompt.strip():
        raise QueueError("请填写要发送的消息。")
    if send_at.timestamp() <= time():
        raise QueueError("请选择未来的发送时间。")
    scheduler(data, "install")
    sandbox = "workspace-write" if writable else "read-only"
    with closing(message_db(data)) as db, db:
        result = db.execute("INSERT INTO scheduled_messages(thread_id,title,send_at,prompt,sandbox,project_name,model,"
                            "reasoning_effort) VALUES (?,?,?,?,?,?,?,?)",
                            (thread_id, chat_title(thread), int(send_at.timestamp()), prompt, sandbox,
                             project_name, model, reasoning_effort))
        return result.lastrowid


def messages(data):
    with closing(message_db(data)) as db:
        return db.execute("""SELECT * FROM scheduled_messages
            ORDER BY CASE WHEN state IN ('queued','running') THEN 0 ELSE 1 END,
            CASE WHEN state IN ('queued','running') THEN send_at ELSE -id END, id""").fetchall()


def cancel_message(data, job_id):
    with closing(message_db(data)) as db, db:
        result = db.execute("UPDATE scheduled_messages SET state='cancelled', detail='' WHERE id=? AND state='queued'",
                            (job_id,))
        if not result.rowcount:
            raise QueueError("此消息已开始处理或结束。")


def result_dir(data, job_id):
    return data / "messages" / f"{job_id:06d}"


def prepare_target(request, thread_id):
    found = request("thread/list", {"currentAccountOnly": True, "includedThreadIds": [thread_id],
                                    "sourceKinds": CHAT_SOURCES, "modelProviders": ["openai"]})["data"]
    thread = next((row for row in found if row["id"] == thread_id and supported(row)), None)
    if thread is None:
        return "failed", "聊天已归档、删除、不可用或属于另一个账号。"
    if thread.get("status", {}).get("type") == "active":
        return "defer", "聊天正在运行，稍后重试。"
    latest = request("thread/turns/list", {"threadId": thread_id, "limit": 1, "sortDirection": "desc",
                                          "itemsView": "notLoaded"})["data"]
    if latest and latest[0].get("status") == "inProgress":
        return "defer", "聊天正在运行，稍后重试。"
    cwd = Path(thread["cwd"])
    if not cwd.is_dir():
        return "failed", "聊天的工作目录已移动或不可访问。"
    return "ready", cwd


def change_state(db, job_id, state, detail):
    with db:
        db.execute("UPDATE scheduled_messages SET state=?, detail=? WHERE id=?", (state, detail, job_id))
    print(f"{datetime.now().isoformat(timespec='seconds')} | {job_id}: {state} | {detail}", flush=True)


def defer(db, job_id, detail, seconds=60):
    with db:
        db.execute("UPDATE scheduled_messages SET retry_at=?, detail=? WHERE id=? AND state='queued'",
                   (int(time()) + seconds, detail, job_id))


def ran_in_chat(folder, thread_id):
    with (folder / "events.jsonl").open(encoding="utf-8", errors="replace") as events:
        for line in events:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "thread.started":
                return event.get("thread_id") == thread_id
    return False


def send_message(db, data, codex, job, cwd):
    now = int(time())
    with db:
        claimed = db.execute("UPDATE scheduled_messages SET state='running', detail='' "
                             "WHERE id=? AND state='queued' AND send_at>? AND send_at<=?",
                             (job["id"], now - GRACE_SECONDS, now))
    if not claimed.rowcount:
        return
    folder = result_dir(data, job["id"])
    try:
        state, detail = run_codex(codex, cwd, job["prompt"], job["sandbox"], folder,
                                  datetime.now() + timedelta(minutes=RUN_MINUTES),
                                  thread_id=job["thread_id"], model=job["model"], reasoning_effort=job["reasoning_effort"])
        if state == "done":
            if ran_in_chat(folder, job["thread_id"]):
                detail = "回复已保存。"
            else:
                state, detail = "interrupted", "日志未能确认目标聊天，请检查 Codex 中的消息记录。"
    except KeyboardInterrupt:
        change_state(db, job["id"], "interrupted", "发送过程已中断，请检查 Codex 中的消息记录。")
        raise
    except OSError as exc:
        state, detail = "failed", str(exc)
    change_state(db, job["id"], state, detail)


def dispatch_due(data):
    with closing(message_db(data)) as db, runner_lock(data) as locked:
        if not locked:
            return
        now = int(time())
        with db:
            db.execute("UPDATE scheduled_messages SET state='interrupted', detail=? WHERE state='running'",
                       ("上一次派发中断，请检查 Codex 中的消息记录。",))
            db.execute("UPDATE scheduled_messages SET state='expired', detail=? WHERE state='queued' AND send_at<=?",
                       ("已超过计划时间 1 小时。", now - GRACE_SECONDS))
        due = db.execute("SELECT * FROM scheduled_messages WHERE state='queued' AND send_at<=? AND retry_at<=? "
                         "ORDER BY send_at, id", (now, now)).fetchall()
        if not due:
            return

        try:
            codex = find_codex()
            with app_server(codex, data) as request:
                require_chatgpt(request)
                windows, reached = quota_snapshot(request)
                if limit_reached(windows, reached):
                    for job in due:
                        defer(db, job["id"], "Codex 额度用尽，等待恢复。", seconds=180)
                    return
                models = None
                model_error = None
                for job in due:
                    state, detail = prepare_target(request, job["thread_id"])
                    if state == "ready" and job["model"]:
                        if models is None:
                            try:
                                models = model_choices(request)
                            except CodexRequestError as exc:
                                models = {}
                                model_error = f"暂时无法读取模型列表：{exc}"
                        if model_error:
                            state, detail = "defer", model_error
                        elif job["model"] not in models:
                            state, detail = "failed", f"当前账号的模型列表里没有 {job['model']}。请重新选择模型。"
                        elif job["reasoning_effort"] and job["reasoning_effort"] not in models[job["model"]].efforts:
                            state, detail = "failed", f"{job['model']} 当前不支持思考等级 {job['reasoning_effort']}。"
                    if state == "ready":
                        break
                    if state == "defer":
                        defer(db, job["id"], detail)
                    else:
                        with db:
                            db.execute("UPDATE scheduled_messages SET state=?, detail=? WHERE id=? AND state='queued'",
                                       (state, detail, job["id"]))
                else:
                    return
        except OPERATION_ERRORS as exc:
            for job in due:
                defer(db, job["id"], f"暂时无法访问 Codex：{exc}")
            print(f"{datetime.now().isoformat(timespec='seconds')} | {exc}", file=sys.stderr)
            return

        send_message(db, data, codex, job, detail)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA)
    parser.add_argument("command", choices=["run", "install", "schedule", "uninstall"])
    args = parser.parse_args(argv)
    data = args.data.resolve()
    if args.command == "run":
        data.mkdir(parents=True, exist_ok=True)
        with (data / "messages.log").open("a", encoding="utf-8", buffering=1) as log:
            with redirect_stdout(log), redirect_stderr(log):
                try:
                    dispatch_due(data)
                except OPERATION_ERRORS as exc:
                    print(f"{datetime.now().isoformat(timespec='seconds')} | {exc}")
                    return 1
    else:
        try:
            print(scheduler(data, args.command))
        except OPERATION_ERRORS as exc:
            print(exc, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
