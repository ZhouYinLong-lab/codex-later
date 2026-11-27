# Codex Later

Windows 桌面工具。先选 Codex 项目和对话，再填写发送时间与消息。到点后，工具用当前 ChatGPT 账号在同一个会话继续，保留聊天上下文。可以同时安排多条消息，派发时依次处理。

[下载 Windows EXE](https://github.com/ZhouYinLong-lab/codex-later/releases/latest) · [查看 Issues](https://github.com/ZhouYinLong-lab/codex-later/issues) · [提交反馈](https://github.com/ZhouYinLong-lab/codex-later/issues/new/choose)

## 启动

需要 Windows 和本机 Codex。支持 Microsoft Store 版 Codex，或 PATH 中较新版本的 `codex.exe`。先用 ChatGPT 账号登录 Codex。

在 [GitHub Releases](https://github.com/ZhouYinLong-lab/codex-later/releases/latest) 下载 Windows x64 EXE，双击即可启动。首次保存计划后，后台任务会从这个文件路径启动。

从源码运行需要 Python 3.11 或以上（含 Tkinter 和 `pythonw.exe`）。解压源码包到固定目录，双击 `launch.cmd`，或在 PowerShell 运行：

```powershell
python .\launcher.pyw
```

1. 在左侧选择项目和对话。可以选择「全部项目」或「无项目」，也可以输入标题实时筛选。选中后，右侧显示「项目 / 对话」、工作目录和会话 ID 末尾，便于区分重名对话。
2. 填写日期和 24 小时制时间（本机时区），选择模型和思考等级，再输入消息。时间默认填入下一次 **00:30**。需要让 Codex 修改项目文件时，勾选「允许修改项目文件」。
3. 点击「加入发送计划」。可以关闭此工具。下方列表会显示项目、对话、模型、思考等级和发送状态，双击可查看完整消息、答复和日志目录。尚未开始的消息可以取消。

工具使用本机 Codex App Server 读取当前账号的非归档本地聊天，再用 `codex exec resume` 按会话 ID 续聊。只在云端的聊天需要先能在本机被 Codex 读取。桌面端已打开聊天时，可重新打开该聊天刷新本地记录。为避免同一会话的运行冲突，定时发送附近尽量避免在其他客户端同时向同一聊天发消息。 [Codex App Server](https://learn.chatgpt.com/docs/app-server) · [Codex 非交互模式](https://learn.chatgpt.com/docs/non-interactive-mode)

项目列表包含当前可见对话所属的项目。工具优先使用 App Server 的项目归属，也兼容桌面端本地保留的旧项目记录。派发时仍以选中的会话 ID 为准。

模型下拉框使用当前账号返回的 Codex 模型列表。「Codex 默认」使用正常的续聊模型设置。计划会保存指明的模型。如果派发时这个模型已从当前账号的列表中移除，计划会显示失败原因，可重新选择另一个模型再安排。

思考等级会随模型更新。选择「Codex 默认」时，界面提供当前列表中各模型共有的等级。思考等级设为「默认」时，使用 Codex 的续聊设置。旧计划也使用默认等级。 [Codex 模型和推理档位](https://learn.chatgpt.com/docs/app-server#list-models-modellist)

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

使用 EXE 时，可在 Windows 任务计划程序中查看 `CodexScheduledMessages-` 开头的任务。要停止后台派发，可运行 `& '.\Codex Later.exe' --scheduler uninstall`。移动 EXE 后，运行 `& '.\Codex Later.exe' --scheduler install` 更新后台任务的启动路径。运行命令时，请将示例中的 EXE 名称换成实际文件名。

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

## 实现原理

1. **加载项目、聊天和模型。** Tkinter 界面在后台通过 `codex app-server --listen stdio://` 发起 JSON-RPC 请求。`thread/list` 按当前账号筛选本地会话，`project/list` 和桌面端本地项目记录用于整理归属。`model/list` 提供模型及各模型支持的思考等级。 [Codex App Server](https://learn.chatgpt.com/docs/app-server)
2. **保存发送计划。** SQLite 记录会话 ID、发送时间、消息、模型和思考等级。首次保存时，Windows 任务计划程序注册一个每分钟检查队列的后台任务。EXE 使用 `--scheduler` 进入后台模式。
3. **到点在原聊天续聊。** 后台检查额度、目标会话和模型设置，再将消息通过标准输入传给 `codex exec resume`。如计划指定了模型和思考等级，会分别传入 `--model` 和 `model_reasoning_effort`。结果和 CLI 日志写入该计划的本地目录。 [Codex 非交互模式](https://learn.chatgpt.com/docs/non-interactive-mode)

`launcher.pyw` 是界面入口。`chat_catalog.py` 整理项目归属，`scheduled_messages.py` 管理发送计划，`night_queue.py` 封装 Codex 和 Windows 调度。项目使用 [MIT 许可](LICENSE)。

Windows 上运行 `python -m unittest -v` 可测试队列逻辑。测试使用本地模拟数据。

源码版在源码目录下的 `data\` 保存 SQLite 队列、消息和日志。EXE 版默认保存到 `%LOCALAPPDATA%\Codex Later`。可以用 `--data` 指定另一目录。

### 构建 Windows EXE

```powershell
python -m pip install pyinstaller
python -m PyInstaller --onefile --windowed --name 'Codex Later' --icon 'assets/codex-later.ico' --add-data 'assets:assets' launcher.pyw
```

生成文件位于 `dist\Codex Later.exe`。同一个 ICO 会嵌入 EXE 资源，并用于程序窗口。 [PyInstaller 构建选项](https://pyinstaller.org/en/stable/usage.html)

## 报告问题和提出建议

界面顶部的「GitHub 仓库」打开项目主页，「反馈问题」打开 GitHub 的模板选择页。也可以直接从浏览器提交。 [新建 Issue](https://github.com/ZhouYinLong-lab/codex-later/issues/new/choose)

- **问题反馈**请写明版本、Windows 版本、复现步骤、预期结果和实际结果。可以从「发送详情」打开日志目录，选取能说明问题的片段。
- **功能建议**请描述使用场景、目前需要哪些操作，以及期望的结果。

Issue 是公开的。贴日志或截图前，请去除账号凭据、私人对话、项目名和本机路径等敏感信息。
