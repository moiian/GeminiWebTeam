# gemini-mesh 2.0 · Gemini 协作信箱

运行在 Windows 11 的本地文件信箱。Win_MCP 写消息，守护进程通过 CDP 投递到人工打开的 Gemini 对话。只有写进信箱的回复会更新状态。程序不读取网页回答，不接管浏览器生命周期。

## 在本机启动

本机 .venv 和两份实际配置已就位。以下命令在 PowerShell 执行。已有对应 CDP 端口可跳过 Chrome 启动命令。每个端口使用独立的用户数据目录。

```powershell
Set-Location 'D:\AI\Gemini协作信箱'
.\.venv\Scripts\Activate.ps1
.\scripts\launch_chrome_profile.ps1 -ProfileDir 'D:\AI\ChromeProfiles\mesh1' -Port 9222
.\scripts\launch_chrome_profile.ps1 -ProfileDir 'D:\AI\ChromeProfiles\mesh2' -Port 9223
```

1. 在每个窗口手动登录，确认模型、Win_MCP 和所需扩展，打开已有的目标对话。检查 Win_MCP 能读写项目下的 data/bus。当前未调整 Win_MCP 授权。若使用其他共享路径，同时更新 mesh.yaml 的 bus_dir 及两份角色模板。
2. 运行 `mesh discover`，根据端口、标题和 URL 核对会话。把 config/mesh.yaml 的两个占位符换成对应的 conversation_id，保留引号。只有一个账号时可把两个不同会话都指向 acct_1 并移除 acct_2。省略 endpoint_id 时会跨端口匹配，重复匹配将暂停投递。只保留实际使用的成员。
3. 按下节核对 `mesh doctor`。确认后运行 `mesh run`。首次启动会生成 data/bus/roster.json，并立即处理已有队列和 outbox 文件。在对应会话中手动提供 prompts 下的角色模板。Ctrl+C 停止，保留浏览器和消息。改配置后重启守护进程。
4. 另开一个已激活环境的终端，运行 `mesh status` 看数量，`mesh queue` 看未完成消息及错误。无法激活时，用 `.\.venv\Scripts\mesh.exe` 替代 mesh。

## 实机选择器核对

doctor 只检查状态，visible 是各选择器可见节点数。候选值均在 config/selectors.json，尚未经过真实网页验证。

|手动准备的页面状态|预期结果|
|---|---|
|对话空闲且输入为空|至少一个输入选择器命中，两次探测后 READY|
|输入少量草稿，暂不发送|BUSY_INPUT_NOT_EMPTY，检查发送按钮候选是否命中，手动移走草稿|
|正常生成期间|BUSY_GENERATING，对应停止按钮可见|
|真实 Win_MCP 权限等待期间|BUSY_MCP_PENDING，确认弹窗消失后候选不再命中|

若弹窗很快被扩展处理，需在能观察到等待状态时再验证。用 Chrome 开发者工具的元素面板定位可见节点，优先采用稳定的属性和局部容器。只修改对应的选择器数组，再运行 doctor。通用对话框可能误判，按实机结果缩小范围。默认 insert_text，可选 fill 或 clipboard_paste（合成粘贴事件，不覆盖系统剪贴板，页面可能拒绝）。提交按钮缺失才降级 Enter。

## 消息与恢复

可直接参考 prompts 的完整 Markdown 示例。每个文件一条消息，唯一 ID，末尾 EOM。任务号和成员 ID 使用字母、数字、下划线、点或短横线。支持 task_assign、discussion、review、deliverable、ack、escalation。超过 3000 字符或 40 个换行时仅投递前 300 字和归档路径。回复必须引用同任务中发给自己的已有消息，链路跳数自动累加，上限沿用更严格的值。

- 归档位于 data/bus/archive/日期/任务号。格式错误持续 10 秒会进入 data/bus/deadletter，旁边有 .error.txt。有效信封的未知成员、越界跳数和重试耗尽记录在数据库 DEAD_LETTER，原文留在归档。纠正协议错误后用新 ID 发送。
- 同一成员按入库顺序等待，忙碌退避 10、20、30 秒，离线退避 15、30、60 秒，达到上限后按上限继续等待。异常按 15、30、60、120 秒重试，第 5 次失败进入死信。投递确认只代表网页提交，收到有效回信才标记 REPLIED。
- 中断或提交不确定进入 NEEDS_MANUAL_REVIEW。先核对目标网页中的消息 ID 和草稿。已提交执行 `mesh mark-delivered <消息ID>`，确认没有提交且草稿已处理再执行 `mesh requeue <消息ID>`。尖括号及其内容替换为实际值。重复 ID 文件不会再次投递。
- 日志 data/logs/mesh.log，SQLite 状态 data/state/mesh.sqlite。阶段记录见 PROGRESS.md。

## 重建开发环境

仅在新副本需要。使用 Python 3.11+，从项目根目录执行。保留已有配置。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -e '.[dev]'
if (!(Test-Path config/mesh.yaml)) { Copy-Item config/mesh.example.yaml config/mesh.yaml }
if (!(Test-Path config/selectors.json)) { Copy-Item config/selectors.example.json config/selectors.json }
.\.venv\Scripts\python.exe -m pytest -q
```

无需安装 Playwright 浏览器。测试使用临时目录、模拟适配器和模拟页面。
