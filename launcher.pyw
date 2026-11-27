"""Windows desktop interface for scheduling a message in an existing Codex chat."""

import argparse
from collections import Counter
from datetime import datetime, timedelta
import os
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from night_queue import DEFAULT_DATA, DEFAULT_START, QueueError
from scheduled_messages import (OPERATION_ERRORS, SCHEDULER_FLAG, add_message, cancel_message, chat_title,
                                fetch_chat_catalog, fetch_models, main as scheduler_main, messages,
                                reasoning_options, result_dir)


BG = "#eff2f6"
APP_ICON = Path(__file__).resolve().parent / "assets" / "codex-later.ico"
WHITE = "#ffffff"
INK = "#19283a"
MUTED = "#506175"
ACCENT = "#1a59cc"
FONT = ("Microsoft YaHei UI", 10)
CHAT_PAGE_SIZE = 60
ALL_CHATS = object()
PROJECTLESS = "无项目"
DEFAULT_MODEL = "Codex 默认"
EFFORT_LABELS = {"none": "关闭", "minimal": "极低", "low": "低", "medium": "中", "high": "高", "xhigh": "很高"}
GUI_ERRORS = OPERATION_ERRORS + (ValueError,)
STATES = {"queued": "待发送", "running": "运行中", "done": "已完成", "cancelled": "已取消",
          "interrupted": "待确认", "expired": "已过期", "failed": "失败"}


def date_fields(now):
    planned = datetime.combine(now.date(), DEFAULT_START)
    if planned <= now:
        planned += timedelta(days=1)
    return planned.strftime("%Y-%m-%d"), planned.strftime("%H"), planned.strftime("%M")


def effort_title(effort):
    return EFFORT_LABELS.get(effort, effort or "默认")


class SchedulerApp:
    def __init__(self, root, data):
        self.root = root
        self.data = data
        self.chats = {}
        self.projects = {}
        self.project_ids = [ALL_CHATS]
        self.models = {}
        self.model_ids = [""]
        self.effort_ids = [""]
        self.loading_models = False
        self.visible_count = CHAT_PAGE_SIZE
        self.scheduled = {}
        self.results = queue.Queue()
        self.search = tk.StringVar()
        self.connection = tk.StringVar(value="正在读取 Codex 聊天…")
        self.target = tk.StringVar(value="从左侧选择项目和对话")
        self.target_path = tk.StringVar()
        self.model_status = tk.StringVar()
        self.notice = tk.StringVar(value="发送前检查额度。因离线、繁忙或额度不足而错过时，最多补发 1 小时。")
        day, hour, minute = date_fields(datetime.now())
        self.day = tk.StringVar(value=day)
        self.hour = tk.StringVar(value=hour)
        self.minute = tk.StringVar(value=minute)
        self.writable = tk.BooleanVar()

        root.title("Codex Later")
        if APP_ICON.is_file():
            root.iconbitmap(str(APP_ICON))
        root.geometry("1140x760")
        root.minsize(960, 680)
        root.configure(background=BG)
        root.option_add("*Font", FONT)
        self.style()
        self.layout()
        self.load_chats()
        self.refresh_jobs()
        root.after(80, self.read_background_results)

    def style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TFrame", background=BG)
        style.configure("Card.TFrame", background=WHITE)
        style.configure("TLabel", background=WHITE, foreground=INK)
        style.configure("Title.TLabel", font=(FONT[0], 13, "bold"))
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("TCheckbutton", background=WHITE, foreground=INK)
        style.configure("TEntry", padding=6)
        style.configure("TSpinbox", padding=6)
        style.configure("TButton", padding=(12, 6), background="#eaf0f8", foreground=INK, borderwidth=0)
        style.map("TButton", background=[("active", "#dce7f6")])
        style.configure("Send.TButton", background=ACCENT, foreground=WHITE, padding=(18, 8))
        style.map("Send.TButton", background=[("disabled", "#637a9e"), ("active", "#1649a7")],
                  foreground=[("disabled", WHITE)])
        style.configure("Treeview", font=FONT, rowheight=31, borderwidth=0,
                        background=WHITE, fieldbackground=WHITE, foreground=INK)
        style.configure("Treeview.Heading", background="#e9eef5", foreground=INK,
                        font=(FONT[0], 9, "bold"), padding=(7, 6), borderwidth=0)
        style.map("Treeview", background=[("selected", "#deebff")], foreground=[("selected", "#103d91")])

    def table(self, parent, columns, rows):
        container = ttk.Frame(parent, style="Card.TFrame")
        tree = ttk.Treeview(container, columns=[column[0] for column in columns], show="headings",
                            selectmode="browse", height=rows)
        for key, title, width, stretch in columns:
            tree.heading(key, text=title, anchor="w")
            tree.column(key, width=width, minwidth=width if not stretch else 80, stretch=stretch)
        scroll = ttk.Scrollbar(container, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        tree.tag_configure("alternate", background="#f5f8fc")
        return container, tree

    def layout(self):
        header = tk.Frame(self.root, bg="#142641", padx=24, pady=16)
        header.pack(fill="x")
        tk.Label(header, text="Codex Later", font=(FONT[0], 19, "bold"), bg="#142641", fg=WHITE).pack(side="left")
        tk.Label(header, textvariable=self.connection, bg="#142641", fg="#dbe8fc").pack(side="right")

        workspace = ttk.Frame(self.root, padding=(16, 15))
        workspace.pack(fill="both", expand=True)
        workspace.columnconfigure(0, weight=2, uniform="panels")
        workspace.columnconfigure(1, weight=3, uniform="panels")
        workspace.rowconfigure(0, weight=3)
        workspace.rowconfigure(1, weight=2)

        chat_card = ttk.Frame(workspace, style="Card.TFrame", padding=16)
        chat_card.grid(row=0, column=0, sticky="nsew", padx=(0, 7), pady=(0, 12))
        ttk.Label(chat_card, text="选择项目和对话", style="Title.TLabel").pack(anchor="w")
        project_bar = ttk.Frame(chat_card, style="Card.TFrame")
        project_bar.pack(fill="x", pady=(10, 0))
        ttk.Label(project_bar, text="项目", style="Muted.TLabel").pack(side="left", padx=(0, 6))
        self.project_box = ttk.Combobox(project_bar, state="readonly", values=("全部项目",))
        self.project_box.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.project_box.current(0)
        self.project_box.bind("<<ComboboxSelected>>", lambda _: self.filter_chats())
        self.refresh_button = ttk.Button(project_bar, text="刷新", command=self.load_chats)
        self.refresh_button.pack(side="left")
        search_bar = ttk.Frame(chat_card, style="Card.TFrame")
        search_bar.pack(fill="x", pady=(6, 8))
        search_entry = ttk.Entry(search_bar, textvariable=self.search)
        search_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        search_entry.bind("<Return>", lambda _: self.filter_chats())
        ttk.Button(search_bar, text="搜索对话", command=self.filter_chats).pack(side="left")
        chat_view, self.chat_table = self.table(chat_card, (("chat", "对话标题", 190, True),
                                                            ("project", "项目", 115, True)), 3)
        self.chat_table.bind("<<TreeviewSelect>>", self.on_chat_selection)
        self.more_button = ttk.Button(chat_card, text="显示更多", command=lambda: self.filter_chats(more=True))
        self.more_button.pack(side="bottom", anchor="e", pady=(8, 0))
        self.more_button.state(["disabled"])
        chat_view.pack(fill="both", expand=True)

        compose = ttk.Frame(workspace, style="Card.TFrame", padding=16)
        compose.grid(row=0, column=1, sticky="nsew", padx=(7, 0), pady=(0, 12))
        ttk.Label(compose, text="安排发送", style="Title.TLabel").pack(anchor="w")
        ttk.Label(compose, textvariable=self.target, wraplength=445).pack(anchor="w", pady=(9, 1))
        ttk.Label(compose, textvariable=self.target_path, style="Muted.TLabel", wraplength=445).pack(anchor="w")
        time_bar = ttk.Frame(compose, style="Card.TFrame")
        time_bar.pack(fill="x", pady=(10, 8))
        ttk.Label(time_bar, text="日期", style="Muted.TLabel").pack(side="left", padx=(0, 7))
        ttk.Entry(time_bar, textvariable=self.day, width=12).pack(side="left", padx=(0, 10))
        ttk.Label(time_bar, text="本机时间", style="Muted.TLabel").pack(side="left", padx=(0, 7))
        ttk.Spinbox(time_bar, from_=0, to=23, format="%02.0f", width=3, textvariable=self.hour, wrap=True).pack(side="left")
        ttk.Label(time_bar, text=":").pack(side="left", padx=4)
        ttk.Spinbox(time_bar, from_=0, to=59, format="%02.0f", width=3, textvariable=self.minute, wrap=True).pack(side="left")
        model_bar = ttk.Frame(compose, style="Card.TFrame")
        model_bar.pack(fill="x", pady=(0, 8))
        model_bar.columnconfigure(1, weight=2)
        model_bar.columnconfigure(3, weight=1)
        ttk.Label(model_bar, text="模型", style="Muted.TLabel").grid(row=0, column=0, padx=(0, 7))
        self.model_box = ttk.Combobox(model_bar, state="readonly", values=(DEFAULT_MODEL,), width=13)
        self.model_box.grid(row=0, column=1, sticky="ew")
        self.model_box.current(0)
        self.model_box.bind("<<ComboboxSelected>>", lambda _: self.update_efforts())
        ttk.Label(model_bar, text="思考等级", style="Muted.TLabel").grid(row=0, column=2, padx=(12, 7))
        self.effort_box = ttk.Combobox(model_bar, state="readonly", values=(effort_title(""),), width=9)
        self.effort_box.grid(row=0, column=3, sticky="ew")
        self.effort_box.current(0)
        ttk.Label(model_bar, textvariable=self.model_status, style="Muted.TLabel").grid(row=0, column=4, padx=(8, 0))
        ttk.Label(compose, text="消息内容", style="Muted.TLabel").pack(anchor="w", pady=(0, 4))
        self.prompt = tk.Text(compose, height=3, width=40, wrap="word", undo=True, padx=10, pady=8,
                              borderwidth=0, highlightthickness=1, highlightbackground="#b9c8db",
                              highlightcolor=ACCENT, fg=INK, background="#fafcff", insertbackground=INK)
        ttk.Label(compose, textvariable=self.notice, style="Muted.TLabel", wraplength=520).pack(
            side="bottom", anchor="w", pady=(7, 0))
        action_bar = ttk.Frame(compose, style="Card.TFrame")
        action_bar.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Checkbutton(action_bar, text="允许修改项目文件", variable=self.writable).pack(side="left")
        self.send_button = ttk.Button(action_bar, text="加入发送计划", style="Send.TButton", command=self.submit)
        self.send_button.pack(side="right")
        self.prompt.pack(fill="both", expand=True)

        planned = ttk.Frame(workspace, style="Card.TFrame", padding=16)
        planned.grid(row=1, column=0, columnspan=2, sticky="nsew")
        plan_header = ttk.Frame(planned, style="Card.TFrame")
        plan_header.pack(fill="x", pady=(0, 8))
        ttk.Label(plan_header, text="发送计划", style="Title.TLabel").pack(side="left")
        self.cancel_button = ttk.Button(plan_header, text="取消发送", command=self.cancel)
        self.cancel_button.pack(side="right")
        self.details_button = ttk.Button(plan_header, text="查看详情", command=self.open_details)
        self.details_button.pack(side="right", padx=6)
        self.cancel_button.state(["disabled"])
        self.details_button.state(["disabled"])
        plan_view, self.plan_table = self.table(planned, (("time", "计划时间", 155, False), ("project", "项目", 100, True),
                                                        ("chat", "目标对话", 165, True), ("model", "模型", 110, True),
                                                        ("effort", "思考等级", 90, False), ("state", "状态", 84, False),
                                                        ("prompt", "消息", 190, True)), 3)
        plan_view.pack(fill="both", expand=True)
        self.plan_table.bind("<<TreeviewSelect>>", self.on_job_selection)
        self.plan_table.bind("<Double-1>", self.open_details)

    def background(self, action, receive):
        def run():
            try:
                self.results.put((receive, action(), None))
            except GUI_ERRORS as exc:
                self.results.put((receive, None, str(exc)))
        threading.Thread(target=run, daemon=True).start()

    def read_background_results(self):
        while True:
            try:
                receive, result, error = self.results.get_nowait()
            except queue.Empty:
                break
            receive(result, error)
        self.root.after(80, self.read_background_results)

    def load_chats(self):
        if self.refresh_button.instate(["disabled"]):
            return
        self.refresh_button.state(["disabled"])
        self.connection.set("正在读取 Codex 项目和对话…")
        self.load_models()

        def loaded(result, error):
            self.refresh_button.state(["!disabled"])
            if error:
                self.connection.set("连接失败 · 点击刷新重试")
                messagebox.showerror("无法读取 Codex 项目和对话", error, parent=self.root)
                return
            selected = self.selected_project()
            self.projects, self.chats = result
            counts = Counter(["全部项目", PROJECTLESS, *self.projects.values()])
            options = [name if counts[name] == 1 else f"{name} · {key[-8:]}" for key, name in self.projects.items()]
            self.project_ids = [ALL_CHATS, None, *self.projects]
            self.project_box.configure(values=("全部项目", PROJECTLESS, *options))
            self.project_box.current(self.project_ids.index(selected) if selected in self.project_ids else 0)
            self.filter_chats()
            self.load_jobs(force=True)
            self.connection.set(f"已连接 Codex · {len(self.chats)} 条本地对话" if self.chats else "暂无本地对话")

        self.background(lambda: fetch_chat_catalog(self.data), loaded)

    def load_models(self):
        if self.loading_models:
            return
        self.loading_models = True
        self.model_status.set("正在读取模型…")

        def loaded(models, error):
            self.loading_models = False
            if error:
                self.model_status.set("读取失败")
                return
            selected = self.selected_model()
            self.models = models
            counts = Counter([DEFAULT_MODEL, *(choice.name for choice in models.values())])
            options = [DEFAULT_MODEL]
            options.extend(choice.name if counts[choice.name] == 1 else f"{choice.name} · {key}"
                           for key, choice in models.items())
            self.model_ids = ["", *models]
            if selected and selected not in models:
                self.model_ids.append(selected)
                options.append(f"{selected}（当前不可用）")
            self.model_box.configure(values=options)
            self.model_box.current(self.model_ids.index(selected))
            self.update_efforts(keep_unavailable=True)
            self.model_status.set("" if models else "暂无列表")
            self.load_jobs(force=True)

        self.background(lambda: fetch_models(self.data), loaded)

    def selected_model(self):
        index = self.model_box.current()
        return self.model_ids[index] if index >= 0 else ""

    def model_title(self, model):
        choice = self.models.get(model)
        return choice.name if choice else model or DEFAULT_MODEL

    def selected_effort(self):
        index = self.effort_box.current()
        return self.effort_ids[index] if index >= 0 else ""

    def update_efforts(self, *, keep_unavailable=False):
        previous = self.selected_effort()
        self.effort_ids = ["", *reasoning_options(self.models, self.selected_model())]
        labels = [effort_title(effort) for effort in self.effort_ids]
        if previous not in self.effort_ids:
            if keep_unavailable:
                self.effort_ids.append(previous)
                labels.append(f"{effort_title(previous)}（不可用）")
            else:
                previous = ""
                self.notice.set("思考等级已切换为默认。可选择新模型支持的档位。")
        self.effort_box.configure(values=labels)
        self.effort_box.current(self.effort_ids.index(previous))

    def selected_project(self):
        index = self.project_box.current()
        return self.project_ids[index] if index >= 0 else ALL_CHATS

    def project_title(self, chat):
        return self.projects.get(chat["project_id"], PROJECTLESS)

    def filter_chats(self, more=False):
        self.visible_count = self.visible_count + CHAT_PAGE_SIZE if more else CHAT_PAGE_SIZE
        project = self.selected_project()
        term = self.search.get().strip().casefold()
        filtered = [row for row in self.chats.values()
                    if (project is ALL_CHATS or row["project_id"] == project) and term in chat_title(row).casefold()]
        selected = self.chat_table.selection()
        self.chat_table.delete(*self.chat_table.get_children())
        for index, row in enumerate(filtered[:self.visible_count]):
            self.chat_table.insert("", "end", iid=row["id"], values=(chat_title(row), self.project_title(row)),
                                   tags=("alternate",) if index % 2 else ())
        if selected and self.chat_table.exists(selected[0]):
            self.chat_table.selection_set(selected[0])
        self.more_button.state(["!disabled" if len(filtered) > self.visible_count else "disabled"])
        self.on_chat_selection()

    def on_chat_selection(self, _event=None):
        selection = self.chat_table.selection()
        chat = self.chats.get(selection[0]) if selection else None
        self.target.set(f"{self.project_title(chat)} / {chat_title(chat)}" if chat else "从左侧选择项目和对话")
        self.target_path.set(f"{chat.get('cwd', '')}  ·  {chat['id'][-8:]}" if chat else "")

    def submit(self):
        try:
            selection = self.chat_table.selection()
            if not selection:
                raise QueueError("请从左侧选择要接收消息的 Codex 对话。")
            chat = self.chats[selection[0]]
            project_name = self.project_title(chat)
            model = self.selected_model()
            if model and model not in self.models:
                raise QueueError("选中的模型当前不可用，请重新选择。")
            effort = self.selected_effort()
            if effort and effort not in reasoning_options(self.models, model):
                raise QueueError("这个思考等级当前不可用，请重新选择。")
            when = datetime.strptime(f"{self.day.get()} {self.hour.get()}:{self.minute.get()}", "%Y-%m-%d %H:%M")
            prompt = self.prompt.get("1.0", "end-1c")
            writable = self.writable.get()
        except ValueError:
            messagebox.showerror("时间格式有误", "日期格式为 YYYY-MM-DD。时间使用 24 小时制。", parent=self.root)
            return
        except QueueError as exc:
            messagebox.showerror("无法安排发送", str(exc), parent=self.root)
            return
        self.send_button.state(["disabled"])

        def added(job_id, error):
            self.send_button.state(["!disabled"])
            if error:
                messagebox.showerror("无法安排发送", error, parent=self.root)
                return
            self.notice.set(f"已安排在 {when:%m-%d %H:%M} 发送。")
            if self.prompt.get("1.0", "end-1c") == prompt:
                self.prompt.delete("1.0", "end")
            self.load_jobs()
            self.plan_table.selection_set(str(job_id))
            self.plan_table.see(str(job_id))

        self.background(lambda: add_message(self.data, chat, when, prompt, writable,
                                            project_name=project_name, model=model, reasoning_effort=effort), added)

    def job_project(self, job):
        chat = self.chats.get(job["thread_id"])
        return job["project_name"] or (self.project_title(chat) if chat else "未记录")

    def load_jobs(self, force=False):
        rows = messages(self.data)
        if not force and rows == list(self.scheduled.values()):
            return
        selected = self.plan_table.selection()
        self.scheduled = {str(row["id"]): row for row in rows}
        self.plan_table.delete(*self.plan_table.get_children())
        for index, (key, row) in enumerate(self.scheduled.items()):
            when = datetime.fromtimestamp(row["send_at"]).strftime("%Y-%m-%d %H:%M")
            preview = " ".join(row["prompt"].split())[:120]
            status = "等待重试" if row["state"] == "queued" and row["detail"] else STATES.get(row["state"], row["state"])
            self.plan_table.insert("", "end", iid=key,
                                   values=(when, self.job_project(row), row["title"], self.model_title(row["model"]),
                                           effort_title(row["reasoning_effort"]), status, preview),
                                   tags=("alternate",) if index % 2 else ())
        if selected and selected[0] in self.scheduled:
            self.plan_table.selection_set(selected[0])
        self.on_job_selection()

    def refresh_jobs(self):
        try:
            self.load_jobs()
        except OPERATION_ERRORS as exc:
            self.notice.set(f"暂时无法读取发送计划：{exc}")
        self.root.after(3500, self.refresh_jobs)

    def selected_job(self):
        selected = self.plan_table.selection()
        return self.scheduled.get(selected[0]) if selected else None

    def on_job_selection(self, _event=None):
        job = self.selected_job()
        self.details_button.state(["!disabled" if job else "disabled"])
        self.cancel_button.state(["!disabled" if job and job["state"] == "queued" else "disabled"])

    def cancel(self):
        job = self.selected_job()
        if job and messagebox.askyesno("取消发送", f"取消发给「{job['title']}」的这条消息？", parent=self.root):
            try:
                cancel_message(self.data, job["id"])
                self.load_jobs()
            except OPERATION_ERRORS as exc:
                messagebox.showerror("无法取消", str(exc), parent=self.root)

    def open_details(self, _event=None):
        job = self.selected_job()
        if job is None:
            return
        window = tk.Toplevel(self.root)
        window.title("发送详情")
        window.geometry("700x520")
        body = ttk.Frame(window, padding=16)
        body.pack(fill="both", expand=True)
        area = tk.Text(body, wrap="word", padx=10, pady=8, bg=WHITE, fg=INK, borderwidth=0, width=60)
        scroll = ttk.Scrollbar(body, command=area.yview)
        area.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        area.pack(fill="both", expand=True)
        when = datetime.fromtimestamp(job["send_at"]).strftime("%Y-%m-%d %H:%M")
        status = STATES.get(job["state"], job["state"])
        target = f"{self.job_project(job)} / {job['title']}"
        model = self.model_title(job["model"])
        effort = effort_title(job["reasoning_effort"])
        area.insert("end", f"{target}\n{when}  ·  {status}\n模型 {model}\n思考等级 {effort}\n会话 ID {job['thread_id']}\n"
                           f"{job['detail']}\n\n消息\n{job['prompt']}")
        folder = result_dir(self.data, job["id"])
        report = folder / "answer.md"
        if report.is_file():
            try:
                area.insert("end", f"\n\nCodex 回复\n{report.read_text(encoding='utf-8', errors='replace')}")
            except OSError as exc:
                area.insert("end", f"\n\n无法读取回复：{exc}")
        area.configure(state="disabled")
        if folder.is_dir():
            ttk.Button(window, text="打开日志目录", command=lambda: os.startfile(folder)).pack(anchor="e", padx=16, pady=(0, 12))


def main():
    if sys.argv[1:2] == [SCHEDULER_FLAG]:
        return scheduler_main(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA)
    args = parser.parse_args()
    root = tk.Tk()
    SchedulerApp(root, args.data.resolve())
    root.mainloop()


if __name__ == "__main__":
    sys.exit(main())
