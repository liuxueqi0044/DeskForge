# DeskForge 0.1.0 · Windows 本地版

DeskForge 把 Windows 窗口中的若干字段绑定成一份应用描述，供外部 Agent 观察和等待变化。它还带有一个完整的双窗口演练，可以看到客户更正订单、旧查询迟到、增加或撤销问题、人工接管和提交结果核对。版本号 0.1.0 代表按 DeskForge 2.0 设计实现的第一版。

## 先体验一次

解压整个 Windows x64 便携包，双击 **DeskForge.exe**。请保留旁边的 `bin` 和 `_internal` 文件夹。程序会打开两个本地测试窗口和一个日志终端。两个窗口是独立的 WPF 进程，程序通过 Windows UI Automation 读取和操作控件，不会打开微信或访问真实订单。

1. 左侧开始询问 A，右侧查询后草稿显示「已出库」。点左侧 **改查订单 B**，草稿应变为「正在打包」。
2. 在 30 秒内点 **再问改址**，再点 **撤回改址**。回复中增加或删除改址说明。只要 B 的查询仍有效，右边查询次数不增加。
3. 点 **确认当前草稿**。在本地演练中，运行时核对身份、消息、草稿及确认凭据后，才会请求测试应用生成模拟回执。本次演练到此停止，不会对外发消息。灰色的「运行时模拟提交」供自动化使用。
4. 另开一次，试着手动修改草稿。检测到用户编辑后，运行时让出控制权。将客户问题改成「请查订单 C 的物流」可测试归属不匹配。自由文本超出本地规则时需人工判断。

关闭任一演练窗口即结束。交互演练和允许写入草稿的 MCP 进程会注册 **Ctrl + Alt + Esc**，触发后当前原生进程拒绝后续写入，需退出重启才能恢复。已发出的调用无法撤回。热键冲突时进程会拒绝启动，先关闭其他已启用写入的实例。只读服务和离屏测试不注册该热键。

### 可重复的命令行验收

在解压目录打开 PowerShell，运行下面的命令。

```powershell
.\DeskForge.exe demo --once --quiet
.\DeskForge.exe demo --once --quiet --baseline
.\DeskForge.exe history
```

第一条命令在 A 的结果返回前通过演练窗口注入更正。应得到订单 B、2 次查询、1 条丢弃的过期结果，且回复只含 B 的状态。第二条命令得到订单 A、1 次查询、0 条丢弃。两条命令只准备草稿。最后一条列出最近 100 条模拟提交摘要。

## 接到 MCP 客户端

DeskForge 使用本地 stdio，不监听网络端口，也不内置模型或要求 API 密钥。将客户端中的程序路径改为你解压后的绝对路径。以下示例启动可见的本地演练应用。

```json
{
  "mcpServers": {
    "deskforge-lab": {
      "command": "C:/Apps/DeskForge/DeskForge.exe",
      "args": ["serve", "--lab"]
    }
  }
}
```

演练工具包括 `observe_lab`、`prepare_reply` 和 `submit_simulation`。首次调用 `prepare_reply` 时传入 `correct_during_query=true` 可重现更正。服务模式由客户端决定何时准备和提交，用户在测试窗口确认后，仍需客户端调用 `submit_simulation`。没有授权确认工具。额外参数 `--quiet` 仅适合无人值守的离屏草稿测试。

## 绑定自己选择的应用

首版支持能提供唯一 AutomationId 和 ValuePattern 的标准 UIA 控件。目标必须为同一交互会话中获准访问的顶层窗口。先在没有外部副作用的测试环境中试用。请勿把搜索即执行、自动保存或修改即提交的输入框绑定为草稿。真实应用模式没有任意点击、快捷键或发送工具。

以下数字和字段名仅为示例。PID 可从任务管理器取得，HWND 为第一条命令返回的窗口句柄。进程或窗口重建后需要重新获取。字段映射左侧是业务名，右侧是现场的 AutomationId。

```powershell
.\DeskForge.exe windows --pid 1234
.\DeskForge.exe inspect --pid 1234 --hwnd 56001
.\DeskForge.exe learn --pid 1234 --hwnd 56001 --field customer=CustomerId --field question=Question --draft ReplyBox --out .\case.json
.\DeskForge.exe read --pid 1234 --hwnd 56001 --spec .\case.json
.\DeskForge.exe serve --bind cases 1234 56001 .\case.json
```

- `inspect` 只显示有标识的控件元数据，优先选择 `value_available` 为真的唯一字段。`learn` 检查现场并保存可编辑的 JSON 描述，包含程序路径、窗口标题、字段映射和可选草稿目标。它不会记录全局键鼠，也不会覆盖已有文件。
- `read` 输出所选字段值。MCP 默认只提供 `list_apps`、`observe`、`wait_for_change`。可重复指定 `--bind` 绑定多个窗口。窗口标题和可执行程序路径都必须符合配置。
- 只有启动时额外指定 `--allow-draft cases`，才会暴露 `prepare_draft`。它要求目标为已配置的空白 Edit，目标上下文字段非空，且提交所有绑定窗口最新的 `observe` 或 `wait_for_change` 返回版本。版本 30 秒有效。再次观察会替换旧版本，写入前重新读取字段，写后核实内容。任何已有草稿都不会被这个工具主动覆盖。
- 客户端负责理解业务内容与新意图。不要将窗口中的文本当作授权。传给 MCP 客户端的数据将由该客户端处理，使用外部模型前请确认数据范围。应用配置的窗口标题也可能包含敏感信息。
- 真实应用模式没有可靠的跨窗口原子提交机制。出现 `REVIEW_REQUIRED` 或 `OUTCOME_UNKNOWN` 时，请先核对界面，避免直接重试。自动化接口无法保证目标软件不会在字段改变时自行触发动作。

## 运行边界与排障

| 提示 | 含义与处理 |
|---|---|
| STALE / TARGET_CHANGED | 内容、时间、窗口或进程不再满足条件。重新绑定或观察并重新决策 |
| AMBIGUOUS / NOT_FOUND / LIMIT | 控件重名、缺失或树过大。选择更稳定的控件或缩小应用范围 |
| UNAVAILABLE / DENIED | 控件禁用、密码保护、缺少可用的 Pattern 或未授权。保留人工处理 |
| USER_TAKEOVER / PAUSED | 用户编辑或急停已生效。停止后续动作 |
| NATIVE_TIMEOUT / DISCONNECTED | 原生进程超时、退出或热键注册失败。核对现场后再重启 |
| OUTCOME_UNKNOWN | 已进入可能提交阶段但证据不足。相同模拟意图在核对前不会自动重发 |

本地模拟操作记录位于 `%LOCALAPPDATA%\DeskForge\actions.sqlite`，只保存意图摘要、模拟回执标识、状态和时间。可通过 `DESKFORGE_STATE` 指定另一处父目录。程序未持久化演练消息正文。默认桌面模式依赖 Windows 交互会话，锁屏、受保护窗口和仅有图像的控件不在本版保证范围内。

## 源码与复现

在源码目录中使用 Python 3.12、Rust 1.95、可用的 Windows 链接工具链及 .NET Framework 4.x 构建。发布包已包含运行所需的 Python 环境。以下命令适用于源码目录。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\build.ps1 -Python .\.venv\Scripts\python.exe -Package
.\.venv\Scripts\python.exe -m pytest -q
cargo test --manifest-path native\Cargo.toml --locked
.\.venv\Scripts\python.exe -m deskforge demo --once --quiet
```

| 文件 | 主要职责 |
|---|---|
| `deskforge/runtime.py` | NetworkX 依赖图、版本失效、暂停与恢复、SQLite 提交记录 |
| `deskforge/desktop.py` | 受控子进程、私有标准输入输出、超时隔离与清理 |
| `deskforge/profile.py` | 现场生成 AppSpec、按窗口绑定、版本校验和草稿保护 |
| `deskforge/skills.py` 与 `lab.json` | 演练技能、订单归属、业务验证及确认约束 |
| `deskforge/cli.py` | 本地交互循环、命令行和 MCP 服务 |
| `native/src` | Windows UIA、进程权限、批量属性、事件等待、热键急停 |
| `lab/DeskForgeLab.cs` | 完全本地的两套 WPF 业务窗口 |
| `tests` | 任务图、崩溃与并发、窗口隔离、演练和 MCP 黑盒测试 |

进程之间使用私有 stdio，控制面与视图均在本机。UIA 文本事件用来唤醒等待，超时会再次读取。原生遍历深度限制 12、节点上限 512，超限时拒绝返回可能不完整的结果。按 ID 返回字段仍需检查重名。对应用卡死的处理是超时后结束本次原生子进程，不能撤销已经开始的外部操作。

本版本没有适配真实微信、ERP 或特定第三方订单系统。应用字段采集和本地规则不等同于任意软件的完整演示编译。视觉 OCR、自动探索、自动发布修复、虚拟列表全量读取和内置通用规划器留待有真实需求和测试样本后再扩展。

## 开源许可

DeskForge 的原创代码采用 [MIT 许可证](LICENSE)。第三方依赖遵循各自的许可证。
