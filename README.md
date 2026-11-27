# Codex Later

Windows 桌面工具。选一个已有的 Codex 聊天，设定发送日期和时间，再写好消息。到点后，工具用当前 ChatGPT 账号在同一个会话继续，保留聊天上下文。可以同时安排多条消息，派发时依次处理。

## 启动

需要 Windows、Python 3.11 或以上（含 Tkinter 和 `pythonw.exe`），以及 Microsoft Store 版 Codex 或较新版本的 `codex.exe`（放在 PATH 中）。先用 ChatGPT 账号登录 Codex。解压源码包到固定目录，双击 `launch.cmd`，或在 PowerShell 运行：

```powershell
python .\launcher.pyw
```

1. 在左侧选择聊天。输入标题关键词可搜索，点击「加载更多」可继续翻页。选中后，右侧会显示完整工作目录和会话 ID 末尾，便于区分重名聊天。
2. 填写日期和 24 小时制时间（本机时区），输入消息。默认填入下一次 **00:30**，默认只读。需要让 Codex 修改项目文件时，勾选「允许修改项目文件」。
3. 点击「加入发送计划」。可以关闭此工具。下方列表会显示发送状态，双击可查看完整消息、答复和日志目录。尚未开始的消息可以取消。

工具使用本机 Codex App Server 读取当前账号的非归档本地聊天，再用 `codex exec resume` 按会话 ID 续聊。只在云端的聊天需要先能在本机被 Codex 读取。桌面端已打开聊天时，可重新打开该聊天刷新本地记录。为避免同一会话的运行冲突，定时发送附近尽量避免在其他客户端同时向同一聊天发消息。 [Codex App Server](https://learn.chatgpt.com/docs/app-server) · [Codex 非交互模式](https://learn.chatgpt.com/docs/non-interactive-mode)

## 定时与额度

- 首次保存计划时注册当前 Windows 用户的后台任务。任务按分钟检查，发送时间可能因启动、额度查询或前一条任务占用而延后。运行时需保持 Windows 用户登录，锁屏可以，电脑需处于唤醒状态。
- 单条消息在计划时间起 **1 小时内**可以补发。如果额度耗尽、聊天繁忙或电脑离线，超过这个时间后消息过期。开始运行的任务上限为 60 分钟。运行中中断时，先在对应 Codex 聊天里确认是否已收到，再决定是否重新安排。
- 每次派发前检查五小时和周额度。五小时额度按账号滚动计算，夜间任务也会占用适用的周额度。账号配置的额外付费额度由账号和服务端决定。 [OpenAI 额度说明](https://help.openai.com/en/articles/20001516-managing-usage-with-gpt-6-astra-in-work-and-codex)

## 管理后台任务

```powershell
python .\scheduled_messages.py schedule
python .\scheduled_messages.py uninstall
```

`uninstall` 移除触发器，保留发送计划和运行记录。再次保存一条计划会重新启用后台任务。搬动目录或更换 Python 前，先从原目录移除触发器，在新目录重新运行 `python .\scheduled_messages.py install`。

## 命令行夜间队列

原来的独立任务队列仍可用。它会在指定时段逐一开启新会话，适合不依赖历史上下文的任务。GUI 定时消息与它共享一个派发锁。

```powershell
python .\night_queue.py usage
python .\night_queue.py add --cwd 'D:\Projects\my-project' --prompt '梳理项目入口、核心模块和测试命令，给出中文报告。'
python .\night_queue.py list
python .\night_queue.py run --now
python .\night_queue.py install --start 23:30 --minutes 300
python .\night_queue.py uninstall
```

`run --now` 立即派发至多一个命令行任务，使用实际额度。`add --prompt-file` 可读取 UTF-8 文件，`--write` 可允许工作区写入。用 `show <id>` 查看详情，`retry <id>` 将失败或中断的任务重新入队。

## 源码与数据

项目使用 MIT 许可，仅依赖 Python 标准库、Windows 任务计划程序和本机 Codex。没有程序内 API 密钥。`launcher.pyw` 是界面，`scheduled_messages.py` 处理定时记录和派发，`night_queue.py` 提供共享的 Codex、额度和 Windows 调度逻辑。

Windows 上运行 `python -m unittest -v` 可测试队列逻辑。测试使用本地模拟数据。

SQLite 队列、消息和运行日志默认存放在源码目录下的 `data\`，该目录已被 Git 忽略。可以用 `--data` 指定另一目录。发布或分享源码时，只打包源码文件，任务内容与日志留在本机。
