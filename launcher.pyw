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
import webbrowser

from night_queue import DEFAULT_DATA, DEFAULT_START, QueueError
from scheduled_messages import (OPERATION_ERRORS, SCHEDULER_FLAG, add_message, cancel_message, chat_title,
                                fetch_chat_catalog, fetch_models, main as scheduler_main, messages,
                                reasoning_options, result_dir)


BG = "#eff3f2"
APP_ICON = Path(__file__).resolve().parent / "assets" / "codex-later.ico"
APP_MARK = APP_ICON.with_name("codex-later-mark.png")
REPOSITORY_URL = "https://github.com/ZhouYinLong-lab/codex-later"
WHITE = "#ffffff"
INK = "#172e2b"
MUTED = "#506561"
ACCENT = "#17675b"
ACCENT_HOVER = "#10564b"
BORDER = "#d8e3df"
FIELD_BORDER = "#79958c"
SOFT = "#f3f7f5"
TINT = "#eaf4ef"
SELECTED = "#dcefe7"
WARNING = "#914b37"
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
        self.search_timer = None
        self.visible_count = CHAT_PAGE_SIZE
        self.scheduled = {}
        self.results = queue.Queue()
        self.search = tk.StringVar()
        self.connection = tk.StringVar(value="正在读取 Codex 聊天…")
        self.target = tk.StringVar(value="从左侧选择对话")
        self.target_path = tk.StringVar()
        self.chat_count = tk.StringVar()
        self.plan_count = tk.StringVar()
        self.model_status = tk.StringVar()
        self.notice = tk.StringVar(value="发送前检查额度。错过计划时间后，最多等待 1 小时。")
        day, hour, minute = date_fields(datetime.now())
        self.day = tk.StringVar(value=day)
        self.hour = tk.StringVar(value=hour)
        self.minute = tk.StringVar(value=minute)
        self.writable = tk.BooleanVar()

        root.title("Codex Later")
        if APP_ICON.is_file():
            root.iconbitmap(str(APP_ICON))
        root.geometry("1180x760")
        root.minsize(960, 680)
        root.configure(background=BG)
        root.option_add("*TCombobox*Listbox.font", FONT)
        self.style()
        self.layout()
        self.search.trace_add("write", self.search_changed)
        self.load_chats()
        self.refresh_jobs()
        root.after(80, self.read_background_results)

    def style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=FONT)
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=WHITE, bordercolor=BORDER, borderwidth=1, relief="solid")
        style.configure("Card.TFrame", background=WHITE)
        style.configure("Target.TFrame", background=TINT)
        style.configure("TLabel", background=WHITE, foreground=INK)
        style.configure("Brand.TLabel", font=(FONT[0], 17, "bold"))
        style.configure("Title.TLabel", font=(FONT[0], 12, "bold"))
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("Target.TLabel", background=TINT, font=(FONT[0], 11, "bold"))
        style.configure("TCheckbutton", background=WHITE, foreground=INK)
        style.map("TCheckbutton", background=[("active", WHITE)])
        for control in ("TEntry", "TCombobox", "TSpinbox"):
            style.configure(control, padding=(8, 5), fieldbackground=WHITE, foreground=INK,
                            bordercolor=FIELD_BORDER, lightcolor=WHITE, darkcolor=WHITE, arrowcolor=MUTED)
            style.map(control, bordercolor=[("focus", ACCENT)],
                      fieldbackground=[("readonly", WHITE)], selectbackground=[("!focus", WHITE)],
                      selectforeground=[("!focus", INK)])
        style.configure("TButton", padding=(12, 6), background=SOFT, foreground=INK,
                        bordercolor=BORDER, borderwidth=1, lightcolor=SOFT, darkcolor=SOFT, relief="flat")
        style.map("TButton", background=[("disabled", WHITE), ("active", TINT)],
                  bordercolor=[("focus", ACCENT)], foreground=[("disabled", MUTED)])
        style.configure("Send.TButton", background=ACCENT, foreground=WHITE, bordercolor=ACCENT,
                        lightcolor=ACCENT, darkcolor=ACCENT, padding=(17, 8))
        style.map("Send.TButton", background=[("disabled", TINT), ("active", ACCENT_HOVER)],
                  foreground=[("disabled", MUTED)], bordercolor=[("disabled", BORDER)])
        style.configure("Vertical.TScrollbar", arrowsize=11, gripcount=0, background="#bccdc6",
                        troughcolor=SOFT, bordercolor=SOFT, lightcolor=WHITE, darkcolor=SOFT, arrowcolor=MUTED)
        style.map("Vertical.TScrollbar", background=[("active", "#9db6ae")])
        style.configure("Treeview", font=FONT, rowheight=34, borderwidth=0,
                        background=WHITE, fieldbackground=WHITE, foreground=INK,
                        bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER, relief="flat")
        style.configure("Treeview.Heading", background=SOFT, foreground=MUTED,
                        font=(FONT[0], 9, "bold"), padding=(9, 7), borderwidth=0,
                        lightcolor=SOFT, darkcolor=SOFT, relief="flat")
        style.map("Treeview", background=[("selected", SELECTED)], foreground=[("selected", INK)])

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
        tree.tag_configure("alternate", background="#f7f9f8")
        return container, tree

    def layout(self):
        header = ttk.Frame(self.root, style="Card.TFrame", padding=(21, 11))
        header.pack(fill="x")
        if APP_MARK.is_file():
            self.header_mark = tk.PhotoImage(master=self.root, file=str(APP_MARK))
            ttk.Label(header, image=self.header_mark).pack(side="left", padx=(0, 10))
        ttk.Label(header, text="Codex Later", style="Brand.TLabel").pack(side="left")
        feedback = ttk.Button(header, text="反馈问题", command=lambda: self.open_github("/issues/new/choose"))
        feedback.pack(side="right")
        repository = ttk.Button(header, text="GitHub 仓库", command=self.open_github)
        repository.pack(side="right", padx=(0, 6))
        self.refresh_button = ttk.Button(header, text="刷新 Codex", command=self.load_chats)
        self.refresh_button.pack(side="right", padx=(0, 12))
        ttk.Label(header, textvariable=self.connection, style="Muted.TLabel").pack(side="right", padx=(6, 14))
        self.connection_dot = tk.Canvas(header, width=9, height=9, background=WHITE, highlightthickness=0)
        self.connection_dot.pack(side="right")
        self.connection_indicator = self.connection_dot.create_oval(1, 1, 8, 8, fill=MUTED, outline="")
        tk.Frame(self.root, height=1, background=BORDER).pack(fill="x")

        workspace = ttk.Frame(self.root, padding=(18, 15))
        workspace.pack(fill="both", expand=True)
        workspace.columnconfigure(0, weight=2, uniform="panels")
        workspace.columnconfigure(1, weight=3, uniform="panels")
        workspace.rowconfigure(0, weight=3, minsize=415)
        workspace.rowconfigure(1, weight=2)

        chat_card = ttk.Frame(workspace, style="Panel.TFrame", padding=(16, 13))
        chat_card.grid(row=0, column=0, sticky="nsew", padx=(0, 7), pady=(0, 12))
        ttk.Label(chat_card, text="选择对话", style="Title.TLabel").pack(anchor="w")
        project_bar = ttk.Frame(chat_card, style="Card.TFrame")
        project_bar.pack(fill="x", pady=(10, 0))
        ttk.Label(project_bar, text="项目", style="Muted.TLabel", width=5).pack(side="left", padx=(0, 6))
        self.project_box = ttk.Combobox(project_bar, state="readonly", values=("全部项目",))
        self.project_box.pack(side="left", fill="x", expand=True)
        self.project_box.current(0)
        self.project_box.bind("<<ComboboxSelected>>", lambda _: self.filter_chats())
        search_bar = ttk.Frame(chat_card, style="Card.TFrame")
        search_bar.pack(fill="x", pady=(6, 10))
        ttk.Label(search_bar, text="搜索", style="Muted.TLabel", width=5).pack(side="left", padx=(0, 6))
        search_entry = ttk.Entry(search_bar, textvariable=self.search)
        search_entry.pack(side="left", fill="x", expand=True)
        search_entry.bind("<Return>", lambda _: self.filter_chats())
        search_entry.bind("<Escape>", lambda _: self.search.set(""))
        chat_view, self.chat_table = self.table(chat_card, (("chat", "对话标题", 190, True),
                                                            ("project", "项目", 108, True)), 3)
        self.chat_table.bind("<<TreeviewSelect>>", self.on_chat_selection)
        chat_footer = ttk.Frame(chat_card, style="Card.TFrame")
        chat_footer.pack(side="bottom", fill="x", pady=(7, 0))
        ttk.Label(chat_footer, textvariable=self.chat_count, style="Muted.TLabel").pack(side="left")
        self.more_button = ttk.Button(chat_footer, text="显示更多", command=lambda: self.filter_chats(more=True))
        self.more_button.state(["disabled"])
        chat_view.pack(fill="both", expand=True)
        self.chat_empty = ttk.Label(chat_view, style="Muted.TLabel")
        self.show_empty(self.chat_empty, "正在读取对话…")

        compose = ttk.Frame(workspace, style="Panel.TFrame", padding=(17, 13))
        compose.grid(row=0, column=1, sticky="nsew", padx=(7, 0), pady=(0, 12))
        ttk.Label(compose, text="安排发送", style="Title.TLabel").pack(anchor="w")
        target_card = ttk.Frame(compose, style="Target.TFrame", padding=(10, 5))
        target_card.pack(fill="x", pady=(9, 0))
        ttk.Label(target_card, textvariable=self.target, style="Target.TLabel", width=1).pack(fill="x")
        target_path = tk.Entry(target_card, textvariable=self.target_path, state="readonly", relief="flat",
                               bg=TINT, readonlybackground=TINT, fg=MUTED, borderwidth=0,
                               highlightthickness=0, selectbackground=SELECTED, font=(FONT[0], 9), width=1)
        target_path.pack(fill="x", pady=(1, 0))
        time_bar = ttk.Frame(compose, style="Card.TFrame")
        time_bar.pack(fill="x", pady=(9, 7))
        ttk.Label(time_bar, text="发送时间", style="Muted.TLabel", width=8).pack(side="left", padx=(0, 7))
        ttk.Entry(time_bar, textvariable=self.day, width=11).pack(side="left", padx=(0, 7))
        ttk.Spinbox(time_bar, from_=0, to=23, format="%02.0f", width=3, textvariable=self.hour, wrap=True).pack(side="left")
        ttk.Label(time_bar, text=":").pack(side="left", padx=4)
        ttk.Spinbox(time_bar, from_=0, to=59, format="%02.0f", width=3, textvariable=self.minute, wrap=True).pack(side="left")
        ttk.Label(time_bar, text="本机时间", style="Muted.TLabel").pack(side="left", padx=(9, 0))
        model_bar = ttk.Frame(compose, style="Card.TFrame")
        model_bar.pack(fill="x", pady=(0, 8))
        model_bar.columnconfigure(1, weight=2)
        model_bar.columnconfigure(3, weight=1)
        ttk.Label(model_bar, text="模型", style="Muted.TLabel", width=8).grid(row=0, column=0, padx=(0, 7), sticky="w")
        self.model_box = ttk.Combobox(model_bar, state="readonly", values=(DEFAULT_MODEL,), width=13)
        self.model_box.grid(row=0, column=1, sticky="ew")
        self.model_box.current(0)
        self.model_box.bind("<<ComboboxSelected>>", lambda _: self.update_efforts())
        ttk.Label(model_bar, text="思考等级", style="Muted.TLabel").grid(row=0, column=2, padx=(12, 7))
        self.effort_box = ttk.Combobox(model_bar, state="readonly", values=(effort_title(""),), width=9)
        self.effort_box.grid(row=0, column=3, sticky="ew")
        self.effort_box.current(0)
        ttk.Label(model_bar, textvariable=self.model_status, style="Muted.TLabel").grid(row=0, column=4, padx=(8, 0))
        ttk.Label(compose, text="消息内容", style="Muted.TLabel").pack(anchor="w", pady=(0, 5))
        editor = ttk.Frame(compose, style="Card.TFrame")
        self.prompt = tk.Text(editor, height=3, width=40, font=FONT, wrap="word", undo=True, padx=11, pady=8,
                              spacing1=2, spacing3=3, borderwidth=0, highlightthickness=1, highlightbackground=FIELD_BORDER,
                              highlightcolor=ACCENT, fg=INK, background=SOFT, insertbackground=INK,
                              selectbackground=SELECTED, selectforeground=INK)
        editor_scroll = ttk.Scrollbar(editor, orient="vertical", command=self.prompt.yview)
        self.prompt.configure(yscrollcommand=editor_scroll.set)
        editor_scroll.pack(side="right", fill="y", padx=(2, 0))
        self.prompt.pack(side="left", fill="both", expand=True)
        ttk.Label(compose, textvariable=self.notice, style="Muted.TLabel", wraplength=470).pack(
            side="bottom", anchor="w", pady=(7, 0))
        action_bar = ttk.Frame(compose, style="Card.TFrame")
        action_bar.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Checkbutton(action_bar, text="允许修改项目文件", variable=self.writable).pack(side="left")
        self.send_button = ttk.Button(action_bar, text="加入发送计划", style="Send.TButton", command=self.submit)
        self.send_button.pack(side="right")
        editor.pack(fill="both", expand=True)

        planned = ttk.Frame(workspace, style="Panel.TFrame", padding=(16, 13))
        planned.grid(row=1, column=0, columnspan=2, sticky="nsew")
        plan_header = ttk.Frame(planned, style="Card.TFrame")
        plan_header.pack(fill="x", pady=(0, 8))
        ttk.Label(plan_header, text="发送计划", style="Title.TLabel").pack(side="left")
        ttk.Label(plan_header, textvariable=self.plan_count, style="Muted.TLabel").pack(side="left", padx=(10, 0))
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
        self.plan_empty = ttk.Label(plan_view, style="Muted.TLabel")
        self.show_empty(self.plan_empty, "暂无发送计划")
        self.plan_table.tag_configure("running", background="#e9f5f0")
        self.plan_table.tag_configure("attention", background="#fbf1ed")
        self.plan_table.bind("<<TreeviewSelect>>", self.on_job_selection)
        self.plan_table.bind("<Double-1>", self.open_details)

    def open_github(self, path=""):
        url = REPOSITORY_URL + path
        try:
            if webbrowser.open(url, new=2):
                return
        except (OSError, webbrowser.Error):
            pass
        messagebox.showinfo("打开 GitHub", f"在浏览器中打开以下地址。\n\n{url}", parent=self.root)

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

    @staticmethod
    def show_empty(label, text):
        if text:
            label.configure(text=text)
            label.place(relx=0.5, rely=0.55, anchor="center")
        else:
            label.place_forget()

    def set_connection(self, text, color):
        self.connection.set(text)
        self.connection_dot.itemconfigure(self.connection_indicator, fill=color)

    def load_chats(self):
        if self.refresh_button.instate(["disabled"]):
            return
        self.refresh_button.state(["disabled"])
        self.set_connection("正在读取 Codex…", MUTED)
        self.load_models()

        def loaded(result, error):
            self.refresh_button.state(["!disabled"])
            if error:
                self.set_connection("连接失败", WARNING)
                if not self.chats:
                    self.show_empty(self.chat_empty, "点击「刷新 Codex」重试")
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
            self.set_connection("已连接 Codex", ACCENT)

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

    def search_changed(self, *_):
        if self.search_timer is not None:
            self.root.after_cancel(self.search_timer)
        self.search_timer = self.root.after(160, self.filter_chats)

    def filter_chats(self, more=False):
        if self.search_timer is not None:
            self.root.after_cancel(self.search_timer)
            self.search_timer = None
        self.visible_count = self.visible_count + CHAT_PAGE_SIZE if more else CHAT_PAGE_SIZE
        project = self.selected_project()
        term = self.search.get().strip().casefold()
        filtered = [row for row in self.chats.values()
                    if (project is ALL_CHATS or row["project_id"] == project) and term in chat_title(row).casefold()]
        selected = self.chat_table.selection()
        position = self.chat_table.yview()[0] if more else 0
        self.chat_table.delete(*self.chat_table.get_children())
        for index, row in enumerate(filtered[:self.visible_count]):
            self.chat_table.insert("", "end", iid=row["id"], values=(chat_title(row), self.project_title(row)),
                                   tags=("alternate",) if index % 2 else ())
        if selected and self.chat_table.exists(selected[0]):
            self.chat_table.selection_set(selected[0])
            if not more:
                self.chat_table.see(selected[0])
        if more:
            self.chat_table.yview_moveto(position)
        total = len(filtered)
        if total > self.visible_count:
            self.chat_count.set(f"显示 {self.visible_count} / {total} 条")
            self.more_button.state(["!disabled"])
            self.more_button.pack(side="right")
        else:
            self.chat_count.set(f"{total} 条对话" if total else "")
            self.more_button.state(["disabled"])
            self.more_button.pack_forget()
        empty = "暂无匹配的对话" if self.chats else "暂无本地对话"
        if self.refresh_button.instate(["disabled"]):
            empty = "正在读取对话…"
        self.show_empty(self.chat_empty, "" if total else empty)
        self.on_chat_selection()

    def on_chat_selection(self, _event=None):
        selection = self.chat_table.selection()
        chat = self.chats.get(selection[0]) if selection else None
        self.target.set(f"{self.project_title(chat)} / {chat_title(chat)}" if chat else "从左侧选择对话")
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
        pending = sum(row["state"] == "queued" for row in rows)
        self.plan_count.set(f"{pending} 条待发送" if pending else "")
        self.show_empty(self.plan_empty, "" if rows else "暂无发送计划")
        self.plan_table.delete(*self.plan_table.get_children())
        for index, (key, row) in enumerate(self.scheduled.items()):
            when = datetime.fromtimestamp(row["send_at"]).strftime("%Y-%m-%d %H:%M")
            preview = " ".join(row["prompt"].split())[:120]
            status = "等待重试" if row["state"] == "queued" and row["detail"] else STATES.get(row["state"], row["state"])
            tags = ("alternate",) if index % 2 else ()
            if row["state"] == "running":
                tags = ("running",)
            elif row["state"] in {"failed", "interrupted"}:
                tags = ("attention",)
            self.plan_table.insert("", "end", iid=key,
                                   values=(when, self.job_project(row), row["title"], self.model_title(row["model"]),
                                           effort_title(row["reasoning_effort"]), status, preview),
                                   tags=tags)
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
        if job is None or (_event is not None and not self.plan_table.identify_row(_event.y)):
            return
        window = tk.Toplevel(self.root)
        window.title("发送详情")
        window.geometry("730x545")
        window.minsize(510, 350)
        window.configure(background=BG)
        when = datetime.fromtimestamp(job["send_at"]).strftime("%Y-%m-%d %H:%M")
        status = STATES.get(job["state"], job["state"])
        if job["state"] == "queued" and job["detail"]:
            status = "等待重试"
        target = f"{self.job_project(job)} / {job['title']}"
        model = self.model_title(job["model"])
        effort = effort_title(job["reasoning_effort"])

        header = ttk.Frame(window, style="Card.TFrame", padding=(17, 13))
        header.pack(fill="x")
        ttk.Label(header, text=target, style="Title.TLabel", width=1).pack(fill="x")
        ttk.Label(header, text=f"{when}  ·  {status}  ·  {model}  ·  思考等级 {effort}",
                  style="Muted.TLabel", width=1).pack(fill="x", pady=(5, 0))

        body = ttk.Frame(window, style="Panel.TFrame", padding=12)
        area = tk.Text(body, wrap="word", padx=10, pady=9, bg=SOFT, fg=INK, borderwidth=0, width=60, font=FONT,
                       spacing1=2, spacing3=3, selectbackground=SELECTED, selectforeground=INK)
        scroll = ttk.Scrollbar(body, command=area.yview)
        area.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y", padx=(2, 0))
        area.pack(fill="both", expand=True)
        area.tag_configure("heading", font=(FONT[0], 11, "bold"), spacing3=6)
        area.tag_configure("meta", foreground=MUTED)
        area.insert("end", f"会话 ID {job['thread_id']}\n", "meta")
        if job["detail"]:
            area.insert("end", f"{job['detail']}\n", "meta")
        area.insert("end", "\n消息\n", "heading")
        area.insert("end", job["prompt"])
        folder = result_dir(self.data, job["id"])
        report = folder / "answer.md"
        if report.is_file():
            try:
                reply = report.read_text(encoding="utf-8", errors="replace")
                area.insert("end", "\n\nCodex 回复\n", "heading")
                area.insert("end", reply)
            except OSError as exc:
                area.insert("end", f"\n\n无法读取回复：{exc}")
        area.configure(state="disabled")
        footer = ttk.Frame(window, padding=(15, 10))
        footer.pack(side="bottom", fill="x")
        ttk.Button(footer, text="关闭", command=window.destroy).pack(side="right")
        if folder.is_dir():
            ttk.Button(footer, text="打开日志目录", command=lambda: os.startfile(folder)).pack(side="right", padx=(0, 8))
        window.bind("<Escape>", lambda _: window.destroy())
        body.pack(fill="both", expand=True, padx=15, pady=(12, 0))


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
