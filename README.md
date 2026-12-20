# gemini-mesh 2.2 · Gemini 协作信箱

运行在 Windows 11 的本地文件信箱。Win_MCP 写消息，守护进程通过 CDP 投递到人工打开的 Gemini 对话。只有写进信箱的回复会更新状态。程序不读取网页回答，不接管浏览器生命周期。

## 双击启动控制台

首次克隆请先按文末说明建立 .venv。双击项目根目录的 `启动协作控制台.bat`，浏览器会在服务就绪后打开 http://127.0.0.1:8765/ 。也可在已激活的环境中执行 `mesh ui` 后手动访问。控制台已包含收件和调度引擎，同一个数据库只运行一个实例。原有 `mesh run` 请先按 Ctrl+C 退出。关闭网页后服务继续运行，在启动窗口按 Ctrl+C 停止。

1. 在「Google 账号」中填写备注名，端口与独立英文目录会自动分配，必要时可展开高级选项。已有账号可直接点击「打开浏览器」。手动登录并打开已有的目标对话，核对模型、Win_MCP 权限和扩展。
2. 点击「发现已开会话」，可将未绑定的窗口设为产品大脑或研究顾问。「添加成员」也可直接粘贴完整会话网址，选择角色模板并确认。若已有占位角色，可直接编辑绑定。名称、定位、专属身份词和会话配置保存在本机 config/mesh.yaml，花名册同步更新。界面写回 YAML 会重新排版并移除注释。未配置的角色可以删除。
3. 点击「刷新状态」检查输入框和工具等待状态。每 30 秒的自动检查只确认端口及标签页在位。「在线」代表已找到页面，「在线空闲」来自上一次精确检查。点击发送身份词前会再次核对。角色专属模板支持 `prompt_template` 指向 prompts 下的 Markdown，界面保存的专属正文优先。
4. 在「协作群聊」选择一个或多个 @ 成员，输入正文，按 Ctrl+Enter 发送。按任务、角色或状态筛选，点击气泡查看全文与逐人投递记录。暂停时仍会收件和归档，已开始的投递可完成，手动发送身份词仍可用。处理异常前核对目标网页是否已经提交。
5. 在「设置」中编辑 AI 之间的回复提示，可预览或恢复默认。保存会更新 `runtime.reply_hint_template`，从下一次生成信封开始生效。`{outbox_dir}` 和 `{message_id}` 会替换为发件箱绝对路径和当前消息 ID。CLI 在下一次启动时加载新配置。

## 制作人模式

群聊固定使用虚拟身份 `PRODUCER`，不需要配置浏览器。发送接口 `POST /api/messages/send` 接收 to（单个成员 ID 或数组）、body，以及可选的 conversation 和 producer_mode。conversation 为空或省略时，先沿用首位被选成员最近收发的任务，再回退到全群最近任务。没有历史消息时使用 GENERAL。顶部选中的具体任务优先，同批收件人共用一个任务号。每个收件人对应独立消息 ID，同一 batch_id 在群聊中合并显示。制作人消息从零跳开始，默认不引用旧消息。

- 默认勾选「不用向我汇报」，使用 directive，提醒 AI 延续原任务，不必单独回复。
- 取消勾选后使用 ask_reply。AI 以 `to: PRODUCER` 和对应的 `reply_to` 回信，归档后直接显示「已送达控制台」，不进入浏览器队列。
- 「清空死信与历史异常」需要确认，只删除死信目录下的错误 Markdown 和诊断文件，并将数据库死信标记为 CLEARED。原始归档、排队、重试和人工复核记录保留，仍需处理的异常继续计数。

从 v2.1 更新时，请先退出旧服务再双击启动。首次启动会为现有数据库补充批次和模式字段。已自定义的成员身份词优先于新版模板，若需要使用新的搭档分派规则，可在编辑成员时清空专属身份词并保存，再发送身份词。

## 草稿与投递处置

默认遇到已有草稿就等待。成员卡片显示「输入框有草稿」或「需人工核对」时可清空草稿，也可在编辑成员时操作。清空本身不会点击发送，已排队的消息仍按调度规则继续。若要暂缓队列可先暂停投递。

在群聊中，需人工核对、死信、重试失败或草稿阻塞的消息会在气泡旁显示红色感叹号。悬停可看原因，点击后可直接处置，无需展开详情。多人消息按异常成员分别操作。群聊内点选处置按钮会立即执行。

| 操作 | 结果 |
| --- | --- |
| 直接发送草稿 | 仅需人工核对时显示，原样提交该会话当前输入框的内容，不重复注入，不校验是否属于这条消息 |
| 清空并重发 | 清空残留草稿，重新检查就绪状态，写入归档消息并提交 |
| 无视草稿强发 | 保留工具和文字前缀，在末尾换行追加消息并一起发送 |
| 标记已送达 | 仅修正本地记录，不操作网页 |

「编辑角色」中的自动追加开关对应 `allow_append_to_draft`，默认关闭。开启后，自动投递会连同输入框内已有的文字一起发送。所有网页操作都会检查生成状态及 MCP 等待状态。只有观察到提交成功后才自动标记已投递。

消息注入后检查完整消息 ID 和有效字符数，忽略空白及零宽字符，达到预期长度的 85% 即可通过。身份词没有信封 ID，只校验有效长度。失败日志含原始长度、有效长度、首尾各 32 字符片段，保存在本地 data/logs。

## 命令行启动

请先准备 .venv 和两份本地配置。以下命令在 PowerShell 执行。已有对应 CDP 端口可跳过 Chrome 启动命令。每个端口使用独立的用户数据目录。

```powershell
Set-Location 'D:\AI\Gemini协作信箱'
.\.venv\Scripts\Activate.ps1
.\scripts\launch_chrome_profile.ps1 -ProfileDir 'D:\AI\ChromeProfiles\mesh1' -Port 9222
.\scripts\launch_chrome_profile.ps1 -ProfileDir 'D:\AI\ChromeProfiles\mesh2' -Port 9223
```

1. 在每个窗口手动登录，确认模型、Win_MCP 和所需扩展，打开已有的目标对话。检查 Win_MCP 能读写项目下的 data/bus。当前未调整 Win_MCP 授权。若使用其他共享路径，请更新 mesh.yaml 的 bus_dir。
2. 运行 `mesh discover`，根据端口、标题和 URL 核对会话。把 config/mesh.yaml 的两个占位符换成对应的 conversation_id，保留引号。只有一个账号时可把两个不同会话都指向 acct_1 并移除 acct_2。省略 endpoint_id 时会跨端口匹配，重复匹配将暂停投递。只保留实际使用的成员。
3. 按下节核对 `mesh doctor`。确认后运行 `mesh run`。首次启动会生成 data/bus/roster.json，并立即处理已有队列和 outbox 文件。手动提供角色模板时先替换双花括号变量，或使用控制台自动渲染发送。Ctrl+C 停止，保留浏览器和消息。改配置后重启守护进程。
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
- 日志 data/logs/mesh.log，SQLite 状态 data/state/mesh.sqlite。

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
