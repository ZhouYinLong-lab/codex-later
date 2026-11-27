"""Run a durable queue of local Codex tasks during a Windows overnight window."""

import argparse
import base64
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, time, timedelta
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import queue
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from time import monotonic


SCRIPT = Path(__file__).resolve()
DEFAULT_DATA = SCRIPT.parent / "data"
if getattr(sys, "frozen", False):
    local_app_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    DEFAULT_DATA = local_app_data / "Codex Later"
DEFAULT_START = time(0, 30)
DEFAULT_MINUTES = 300
POWERSHELL = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
NO_WINDOW = subprocess.CREATE_NO_WINDOW


class QueueError(Exception):
    pass


def clock_time(value):
    try:
        return datetime.strptime(value, "%H:%M").time()
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use HH:MM in 24-hour time.") from exc


def minutes(value):
    if value.isdecimal() and 1 <= int(value) <= 720:
        return int(value)
    raise argparse.ArgumentTypeError("Use a whole number from 1 to 720.")


def overnight_end(now, start, duration):
    beginning = datetime.combine(now.date(), start)
    if now < beginning:
        beginning -= timedelta(days=1)
    end = beginning + timedelta(minutes=duration)
    return end if now < end else None


def connect(data):
    data.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(data / "queue.sqlite3", timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id INTEGER PRIMARY KEY, cwd TEXT NOT NULL, prompt TEXT NOT NULL,
        sandbox TEXT NOT NULL, timeout_minutes INTEGER NOT NULL,
        state TEXT NOT NULL DEFAULT 'queued', attempt INTEGER NOT NULL DEFAULT 0,
        detail TEXT NOT NULL DEFAULT '')""")
    return db


@contextmanager
def runner_lock(data):
    # Windows releases the lock even if the runner crashes.
    with (data / "runner.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def shell(script):
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-EncodedCommand",
         base64.b64encode(script.encode("utf-16-le")).decode("ascii")],
        capture_output=True, encoding="utf-8", errors="replace", timeout=25,
        creationflags=NO_WINDOW,
    )
    if result.returncode != 0:
        raise QueueError(result.stderr.strip() or "Windows PowerShell failed.")
    return result.stdout.strip()


def find_codex():
    on_path = shutil.which("codex.exe")
    if on_path:
        return Path(on_path)
    # Task Scheduler may have a different PATH from the desktop app.
    location = shell("$p = Get-AppxPackage -Name 'OpenAI.Codex'; $p.InstallLocation")
    if location:
        bundled = Path(location) / "app/resources/codex.exe"
        if bundled.is_file():
            return bundled
    raise QueueError("Codex CLI could not be found. Install Codex or put codex.exe on PATH.")


def codex_environment():
    # Start a standalone CLI even when invoked from inside a Codex desktop task.
    removed = {
        "OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL",
        "CODEX_APP_TOOLS_PIPE_PATH", "CODEX_INTERNAL_ORIGINATOR_OVERRIDE", "CODEX_PERMISSION_PROFILE",
        "CODEX_SESSION_ID", "CODEX_SHELL", "CODEX_TASK_WORKSPACE_VERIFYING_IDENTITY", "CODEX_THREAD_ID",
        "CODEX_TOOL_CALL_ID", "CODEX_WINDOWS_REGISTERED_CORE", "CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY",
    }
    return {key: value for key, value in os.environ.items() if key.upper() not in removed}


class CodexRequestError(QueueError):
    def __init__(self, method, error):
        self.code = error.get("code")
        super().__init__(f"{method}: {error.get('message', 'Request failed')}")


@contextmanager
def app_server(codex, cwd, *, experimental=False):
    """Open a short-lived connection to the local Codex App Server."""
    with subprocess.Popen(
        [str(codex), "app-server", "--listen", "stdio://"], cwd=cwd,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        encoding="utf-8", errors="replace", env=codex_environment(), creationflags=NO_WINDOW,
    ) as server:
        replies = queue.Queue()

        def collect_replies():
            for line in server.stdout:
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(message, dict) and "id" in message:
                    replies.put(message)
            replies.put(None)

        reader = threading.Thread(target=collect_replies, daemon=True)
        reader.start()
        next_id = 0

        def request(method, params=None, notification=False):
            nonlocal next_id
            message = {"method": method}
            if not notification:
                request_id = next_id
                next_id += 1
                message["id"] = request_id
            if params is not None:
                message["params"] = params
            server.stdin.write(json.dumps(message) + "\n")
            server.stdin.flush()
            if notification:
                return None
            deadline = monotonic() + 20
            while True:
                response = replies.get(timeout=max(0, deadline - monotonic()))
                if response is None:
                    raise QueueError("Codex App Server closed the connection.")
                if response.get("id") == request_id:
                    if "error" in response:
                        raise CodexRequestError(method, response["error"])
                    return response["result"]

        try:
            params = {"clientInfo": {"name": "codex_night_queue", "version": "2.0"}}
            if experimental:
                params["capabilities"] = {"experimentalApi": True}
            request("initialize", params)
            request("initialized", notification=True)
            yield request
        except (queue.Empty, BrokenPipeError) as exc:
            raise QueueError("Codex App Server did not respond. Check login and connectivity.") from exc
        finally:
            try:
                server.stdin.close()
            except BrokenPipeError:
                pass
            try:
                server.wait(timeout=2)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
            reader.join()


def require_chatgpt(request):
    account = request("account/read", {"refreshToken": False}).get("account") or {}
    if account.get("type") != "chatgpt":
        raise QueueError("请先在 Codex 中使用 ChatGPT 账号登录。")


def quota_snapshot(request):
    result = request("account/rateLimits/read")
    buckets = result.get("rateLimitsByLimitId") or {}
    limits = buckets.get("codex") or result.get("rateLimits") or {}
    windows = [limits[key] for key in ("primary", "secondary") if limits.get(key)]
    if not windows or any(not isinstance(window.get("usedPercent"), (int, float)) for window in windows):
        raise QueueError("Codex did not provide usage percentages. Queue left paused.")
    return windows, limits.get("rateLimitReachedType")


def read_limits(codex, cwd):
    with app_server(codex, cwd) as request:
        require_chatgpt(request)
        return quota_snapshot(request)


def limit_reached(windows, reached):
    return reached or any(window["usedPercent"] >= 100 for window in windows)


def print_limits(windows):
    for window in windows:
        reset = window.get("resetsAt")
        when = datetime.fromtimestamp(reset).isoformat(sep=" ", timespec="minutes") if reset else "unknown"
        print(f"Usage ({window.get('windowDurationMins') or '?'} min) "
              f"{window['usedPercent']:g}% used | reset {when}")


def attempt_dir(data, job):
    return data / "jobs" / f"{job['id']:06d}" / f"attempt-{job['attempt']:03d}"


def finish(db, job_id, state, detail):
    with db:
        db.execute("UPDATE jobs SET state = ?, detail = ? WHERE id = ?", (state, detail, job_id))
    print(f"Job {job_id}: {state} ({detail})", flush=True)


def stop_process_tree(process):
    subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    if process.poll() is None:
        process.kill()
    process.wait()


def run_codex(codex, cwd, prompt_text, sandbox, folder, end, thread_id=None, *, model="", reasoning_effort=""):
    folder.mkdir(parents=True, exist_ok=False)
    report = folder / "answer.md"
    args = [str(codex), "exec", "--sandbox", sandbox,
            "-c", 'approval_policy="never"', "-c", 'model_provider="openai"',
            "-c", 'forced_login_method="chatgpt"', "-c", 'service_tier="default"',
            "--color", "never", "--json",
            "--skip-git-repo-check", "--output-last-message", str(report)]
    if thread_id is not None:
        args.extend(["resume", "--all"])
    if model:
        args.append(f"--model={model}")
    if reasoning_effort:
        args.extend(["-c", f"model_reasoning_effort={json.dumps(reasoning_effort)}"])
    if thread_id is not None:
        args.append(thread_id)
    args.append("-")
    with (folder / "events.jsonl").open("wb") as out, (folder / "stderr.log").open("wb") as err:
        with tempfile.TemporaryFile() as prompt:
            prompt.write(prompt_text.encode("utf-8"))
            prompt.seek(0)
            if datetime.now() >= end:
                return "queued", "Dispatch window closed"
            with subprocess.Popen(args, cwd=cwd, stdin=prompt, stdout=out, stderr=err,
                                  env=codex_environment(), creationflags=NO_WINDOW) as process:
                try:
                    while (remaining := (end - datetime.now()).total_seconds()) > 0:
                        try:
                            exit_code = process.wait(timeout=min(remaining, 15))
                        except subprocess.TimeoutExpired:
                            continue
                        break
                    else:
                        stop_process_tree(process)
                        return "interrupted", "运行超时，发送状态请以 Codex 聊天记录为准。"
                except KeyboardInterrupt:
                    stop_process_tree(process)
                    raise
    if exit_code == 0 and report.is_file() and report.stat().st_size:
        return "done", str(report)
    return "failed", f"Codex 退出码 {exit_code}。日志目录 {folder}"


def execute_job(db, data, codex, job, end):
    print(f"Starting job {job['id']} in {job['cwd']} ({job['sandbox']})", flush=True)
    try:
        state, detail = run_codex(codex, job["cwd"], job["prompt"], job["sandbox"], attempt_dir(data, job), end)
    except KeyboardInterrupt:
        finish(db, job["id"], "interrupted", "Stopped manually")
        raise
    finish(db, job["id"], state, detail)


def run_queue(db, args):
    with runner_lock(args.data) as locked:
        if not locked:
            print("Another queue runner is active.")
            return
        with db:
            db.execute("UPDATE jobs SET state = 'interrupted', detail = 'Previous runner stopped' "
                       "WHERE state = 'running'")
        now = datetime.now()
        window_end = None if args.now else overnight_end(now, args.start, args.minutes)
        if not args.now and window_end is None:
            print("Outside the configured night window.")
            return
        codex = None
        while args.now or datetime.now() < window_end:
            job = db.execute("SELECT * FROM jobs WHERE state = 'queued' ORDER BY id LIMIT 1").fetchone()
            if job is None:
                print("Queue is empty.")
                return
            if not Path(job["cwd"]).is_dir():
                finish(db, job["id"], "failed", "Working directory no longer exists")
                if args.now:
                    return
                continue
            if codex is None:
                codex = find_codex()
            windows, reached = read_limits(codex, args.data)
            print_limits(windows)
            if limit_reached(windows, reached):
                print("Codex usage limit reached. Remaining jobs stay queued.")
                return
            end = datetime.now() + timedelta(minutes=job["timeout_minutes"])
            if window_end is not None:
                if datetime.now() >= window_end:
                    return
                end = min(end, window_end)
            with db:
                claimed = db.execute("UPDATE jobs SET state = 'running', attempt = attempt + 1, detail = '' "
                                     "WHERE id = ? AND state = 'queued' RETURNING *", (job["id"],)).fetchone()
            if claimed is None:
                continue
            try:
                execute_job(db, args.data, codex, claimed, end)
            except OSError as exc:
                finish(db, claimed["id"], "failed", str(exc))
            if args.now:
                return


SCHEDULER = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$cfg = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__CONFIG__')) | ConvertFrom-Json
$svc = New-Object -ComObject 'Schedule.Service'
$svc.Connect()
$folder = $svc.GetFolder('\')
if ($cfg.command -eq 'uninstall') {
    if ($folder.GetTasks(0) | Where-Object { $_.Name -eq $cfg.name }) {
        $folder.DeleteTask($cfg.name, 0)
        Write-Output "Removed $($cfg.name)"
    } else { Write-Output "Schedule is absent: $($cfg.name)" }
    exit
}
if ($cfg.command -eq 'schedule') {
    $task = $folder.GetTasks(0) | Where-Object { $_.Name -eq $cfg.name }
    if ($task) {
        $trigger = $task.Definition.Triggers.Item(1)
        Write-Output "Task: $($cfg.name) | enabled: $($task.Enabled) | next: $($task.NextRunTime)"
        Write-Output "Start: $($trigger.StartBoundary) | repeat: $($trigger.Repetition.Interval) for $($trigger.Repetition.Duration)"
    } else { Write-Output "Schedule is absent: $($cfg.name)" }
    exit
}
if ($cfg.timed) {
    $current = $folder.GetTasks(0) | Where-Object { $_.Name -eq $cfg.name }
    if ($current -and $current.Enabled -and $current.Definition.Actions.Item(1).Arguments -eq $cfg.arguments `
            -and $current.Definition.Actions.Item(1).Path -eq $cfg.python) {
        Write-Output "Already installed: $($cfg.name)"
        exit
    }
}
$def = $svc.NewTask(0)
$def.RegistrationInfo.Description = 'Dispatches the local Codex message queue.'
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$def.Principal.UserId = $sid
$def.Principal.LogonType = 3
$def.Settings.MultipleInstances = 2
$def.Settings.DisallowStartIfOnBatteries = $false
$def.Settings.StopIfGoingOnBatteries = $false
$def.Settings.WakeToRun = $cfg.wake
$def.Settings.ExecutionTimeLimit = "PT$($cfg.minutes + 5)M"
if ($cfg.timed) {
    $trigger = $def.Triggers.Create(1)
    $trigger.StartBoundary = (Get-Date).AddMinutes(1).ToString('yyyy-MM-ddTHH:mm:00')
    $trigger.Repetition.Interval = 'PT1M'
    $def.Settings.StartWhenAvailable = $true
} else {
    $trigger = $def.Triggers.Create(2)
    $trigger.StartBoundary = (Get-Date).ToString('yyyy-MM-dd') + 'T' + $cfg.start + ':00'
    $trigger.DaysInterval = 1
    if ($cfg.minutes -gt 15) {
        $trigger.Repetition.Interval = 'PT15M'
        $trigger.Repetition.Duration = "PT$($cfg.minutes)M"
    }
}
$action = $def.Actions.Create(0)
$action.Path = $cfg.python
$action.Arguments = $cfg.arguments
$action.WorkingDirectory = $cfg.working_directory
$task = $folder.RegisterTaskDefinition($cfg.name, $def, 6, $sid, $null, 3, $null)
Write-Output "Installed $($task.Name) | next: $($task.NextRunTime)"
"""


def schedule_config(command, data, prefix):
    name_key = hashlib.sha256(str(data).casefold().encode("utf-8")).hexdigest()[:12]
    return {"command": command, "name": f"{prefix}-{name_key}"}


def schedule_action(script, *args):
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.is_file():
        raise QueueError("Windows 定时发送需要含 pythonw.exe 的 Python 安装。")
    return {"python": str(pythonw), "arguments": subprocess.list2cmdline([str(script), *args]),
            "working_directory": str(script.parent)}


def apply_schedule(config):
    encoded = base64.b64encode(json.dumps(config).encode("utf-8")).decode("ascii")
    return shell(SCHEDULER.replace("__CONFIG__", encoded))


def manage_schedule(args):
    config = schedule_config(args.command, args.data, "CodexNightQueue")
    if args.command == "install":
        start = args.start.strftime("%H:%M")
        config.update(schedule_action(SCRIPT, "--data", str(args.data), "run", "--start", start,
                                      "--minutes", str(args.minutes), "--scheduled"))
        config.update(start=start, minutes=args.minutes, wake=args.wake)
        if args.dry_run:
            print(json.dumps(config, ensure_ascii=False, indent=2))
            return
    print(apply_schedule(config))


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA, help="queue and log directory")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="enqueue a Codex task")
    add.add_argument("--cwd", type=Path, required=True, help="working directory for this task")
    source = add.add_mutually_exclusive_group(required=True)
    source.add_argument("--prompt")
    source.add_argument("--prompt-file", type=Path)
    add.add_argument("--write", action="store_true", help="allow writing inside the workspace")
    add.add_argument("--timeout", type=minutes, default=60, help="per-job limit in minutes (default: 60)")
    for command in ("show", "retry", "cancel"):
        commands.add_parser(command).add_argument("id", type=int)
    commands.add_parser("list", help="list all queued jobs and their states")
    commands.add_parser("usage", help="read ChatGPT Codex usage from the CLI")
    for command in ("run", "install"):
        action = commands.add_parser(command)
        action.add_argument("--start", type=clock_time, default=DEFAULT_START, help="local start (default: 00:30)")
        action.add_argument("--minutes", type=minutes, default=DEFAULT_MINUTES, help="window length (default: 300)")
        if command == "run":
            action.add_argument("--now", action="store_true", help="dispatch up to one job now")
            action.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
        else:
            action.add_argument("--wake", action="store_true", help="ask Windows to wake the computer")
            action.add_argument("--dry-run", action="store_true", help="preview the schedule without registering it")
    commands.add_parser("schedule", help="show the installed Windows schedule")
    commands.add_parser("uninstall", help="remove this queue's schedule")
    return parser.parse_args()


def dispatch(args):
    if args.command in ("install", "schedule", "uninstall"):
        manage_schedule(args)
        return
    with closing(connect(args.data)) as db:
        if args.command == "add":
            cwd = args.cwd.resolve(strict=True)
            prompt = args.prompt_file.read_text(encoding="utf-8-sig") if args.prompt_file else args.prompt
            if not cwd.is_dir() or not prompt.strip():
                raise QueueError("Provide an existing working directory and a non-empty prompt.")
            sandbox = "workspace-write" if args.write else "read-only"
            with db:
                result = db.execute("INSERT INTO jobs(cwd, prompt, sandbox, timeout_minutes) VALUES (?, ?, ?, ?)",
                                    (str(cwd), prompt, sandbox, args.timeout))
            print(f"Queued job {result.lastrowid}")
        elif args.command == "list":
            for job in db.execute("SELECT * FROM jobs ORDER BY id"):
                summary = " ".join(job["prompt"].split())[:100]
                print(f"{job['id']:5d} {job['state']:12s} {job['cwd']} | {summary}")
        elif args.command == "show":
            job = db.execute("SELECT * FROM jobs WHERE id = ?", (args.id,)).fetchone()
            if job is None:
                raise QueueError(f"No job with ID {args.id}.")
            print(f"Job {job['id']} | {job['state']} | {job['cwd']} | {job['sandbox']}")
            if job["attempt"]:
                print(f"Latest attempt: {attempt_dir(args.data, job)}")
            if job["detail"]:
                print(job["detail"])
            print(job["prompt"])
        elif args.command in ("retry", "cancel"):
            eligible = ("failed", "interrupted", "cancelled") if args.command == "retry" else ("queued",)
            target = "queued" if args.command == "retry" else "cancelled"
            placeholders = ",".join("?" for _ in eligible)
            with db:
                changed = db.execute(f"UPDATE jobs SET state = ?, detail = '' WHERE id = ? "
                                     f"AND state IN ({placeholders})", (target, args.id, *eligible))
            if not changed.rowcount:
                raise QueueError(f"Job {args.id} is missing or its current state does not allow {args.command}.")
            print(f"Job {args.id}: {target}")
        elif args.command == "usage":
            windows, reached = read_limits(find_codex(), args.data)
            print_limits(windows)
            if reached:
                print(f"Limit status: {reached}")
        else:
            run_queue(db, args)


def main():
    args = parse_args()
    args.data = args.data.resolve()

    def run():
        try:
            dispatch(args)
        except (QueueError, OSError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            return 130
        return 0

    if getattr(args, "scheduled", False):
        args.data.mkdir(parents=True, exist_ok=True)
        with (args.data / "scheduler.log").open("a", encoding="utf-8", buffering=1) as log:
            with redirect_stdout(log), redirect_stderr(log):
                print(f"\n{datetime.now().isoformat(sep=' ', timespec='seconds')} | scheduled run")
                return run()
    return run()


if __name__ == "__main__":
    sys.exit(main())
