# OpenCode Commit Message

VS Code 扩展：用 [opencode](https://opencode.ai) 生成 Git commit message，替代 GitHub Copilot 的「生成提交信息」按钮。

- 源码控制视图标题栏的 ✨ 按钮 / `Ctrl+Alt+G`
- 读取 `git diff --cached`，调用 `opencode run`，把结果直接写进 SCM 输入框
- 支持取消、超时、自定义模型 / 指令 / agent
- 零依赖，无需编译

> 官方 `sst-dev.opencode` 扩展只负责在终端里打开 opencode，不提供 commit message 生成；
> 本扩展补的正是 Copilot 那个 ✨ 按钮。

仓库同时包含面向 [Winc](https://winc.si) `0.4.1-nightly.1` 及以上版本的代码插件，位于
`winc/` 目录，见[下面的 Winc 插件](#winc-插件)章节。

## 安装

方式一，本地文件夹（改完源码重跑一次即可）：

```sh
./install.sh
```

方式二，安装打包好的 VSIX：

```sh
code --install-extension opencode-commit-message-0.1.0.vsix
```

装完在 VS Code 里执行 `Developer: Reload Window`。

> `install.sh` 会把文件复制到 `~/.vscode/extensions/opencode.opencode-commit-message-<version>/`。
> 修改源码后重新运行一次 `./install.sh` 并 reload。
> 想重新打包：`npm run package`。

## 使用

1. 暂存改动（`git add`）。
2. 点 Source Control 标题栏的 ✨，或按 `Ctrl+Alt+G`。
3. 生成结果写入提交输入框，按需修改后提交。

也可以在命令面板执行 **OpenCode: Generate Commit Message (opencode)**。

## 配置

| 设置 | 默认值 | 说明 |
| --- | --- | --- |
| `opencodeCommit.command` | `opencode` | 可执行文件路径。GUI 启动的 VS Code 常常找不到 `~/.opencode/bin`，这时填绝对路径。 |
| `opencodeCommit.args` | `["run", "--archived"]` | 模型/agent 参数之前的基础参数。老版本 opencode 没有 `--archived` 时改成 `["run"]`。 |
| `opencodeCommit.agent` | *(空)* | `--agent` 的值。留空用 opencode 自己的默认 agent（推荐，任何仓库都能用）。想用仓库内的提示词模板，把 `.opencode/agents/commit-msg.md` 复制到你要提交的仓库，再填 `commit-msg`。 |
| `opencodeCommit.model` | *(空)* | `--model` 的值，例如 `google/gemini-3.8-flash` 或者自定义模型 gemini-proxy/gemini-2.5-flash。留空用默认模型。 |
| `opencodeCommit.instructions` | *(空)* | 附加到 prompt 的额外要求，例如「用中文」「subject 不超过 50 字符」。 |
| `opencodeCommit.maxDiffChars` | `60000` | 发给模型的 diff 字符上限，超出截断。 |
| `opencodeCommit.timeoutSeconds` | `120` | 超时时间。 |

### 可选：用自带的 `commit-msg` agent

默认配置不指定 agent，直接用 opencode 的默认 agent，因此在任何仓库里都能工作。
如果你想要更稳定的「只输出提交信息、不调用工具」的行为，本仓库提供了
`.opencode/agents/commit-msg.md` 作为模板：

```sh
mkdir -p .opencode/agents
cp /path/to/opencode-commit-vscode/.opencode/agents/commit-msg.md .opencode/agents/
```

然后把 `opencodeCommit.agent` 设为 `commit-msg`。agent 文件按仓库解析，所以每个
你要提交的仓库都需要放一份（或放到 `~/.config/opencode/agent/` 全局生效）。

## 关闭 Copilot 的生成按钮

VS Code 1.124 的内置 Copilot 没有单独的「只关提交信息生成」开关（只有
`github.copilot.chat.commitMessageGeneration.instructions`），所以：

- 想彻底换成 opencode（推荐）：`"chat.disableAIFeatures": true`，Copilot 的输入框
  ✨ 按钮会一起消失，只留下本扩展的按钮。
- 想保留 Copilot 补全：什么都不用改，两个 ✨ 会并排出现（Copilot 的在输入框内，
  本扩展同时也在输入框和标题栏提供按钮）。

本扩展自己在 `scm/title`（标题栏）和 `scm/inputBox`（输入框）各贡献了一个入口，
只想要标题栏那个，删掉 `package.json` 里 `scm/inputBox` 那一段即可。

## 排错

- **找不到 opencode**：把 `opencodeCommit.command` 设成 `which opencode` 的输出（例如 `/home/you/.opencode/bin/opencode`）。
- **生成失败 / 空消息**：扩展会用通知显示 stderr 的最后一条错误（如额度用尽、provider 不可达）。点「Show Output」看完整日志。
- **没有暂存内容**：会提示 `no staged changes`，不会调用模型。
- **`Agent not found: "commit-msg"`**：说明你设了 `opencodeCommit.agent`，但当前仓库没有这个 agent。把设置留空（默认值），或把 `.opencode/agents/commit-msg.md` 复制到该仓库。

## Winc 插件

`winc/` 是 Winc `0.4.1-nightly.1` 以上的 `code` 类型插件，沿用 VS Code 扩展的暂存区 diff 读取、提示词组装、输出清理、配置项、候选可执行文件回退以及超时/取消/错误处理语义。区别在于 Winc 目前没有把文本直接写进 Git 提交信息框的接口，所以 Winc 版把生成结果放在插件页面里，提供可编辑的多行输入框和「复制」按钮，由用户粘贴到 Git 提交框。

### 安装与加载

- 在 Winc 的 **设置 → 插件** 中选择加载开发插件（Load Development Plugin），选择本仓库的 `winc/` 目录或打包后的 ZIP。
- 首次运行按提示批准权限：`python3` 用于启动插件主进程，`process` 允许插件通过 `winc/run` 在工作区主机上启动 `git`、`opencode` 或自定义路径。
- 运行环境需要：`python3`、`git`、`opencode`（在运行工作区的主机上）；另外准备一个本机剪贴板命令用于「复制」：Wayland 的 `wl-copy`，X11 的 `xclip` / `xsel`，macOS 的 `pbcopy` 或 Windows 的 `clip`。找不到剪贴板命令时仍可生成，但需要在页面里手动选中文本复制。
- 检查清单和打包：

```sh
winc plugin check winc
winc plugin pack winc
```

修改插件后，重新加载插件或重启 Winc 的插件进程即可生效。

### 使用

1. 暂存改动（`git add`）。
2. 用以下任一方式触发生成：
   - 点击状态栏的 **OpenCode 提交信息** 按钮打开页面，再点击 **生成**；
   - 按 `Ctrl+Alt+G`（macOS 上为 `Cmd+Alt+G`）；
   - 在 Git 仓库或项目菜单中点击 **生成提交信息（OpenCode）**。
3. 生成完成后，提交信息会出现在页面中间的多行输入框里，可直接修改。Winc 无法直接写入 Git 提交框：点击 **复制**（复制到运行 Winc 的本机剪贴板，远端工作区也一样），再粘贴到 Git 的提交信息输入框。
4. 生成过程中可以点击 **取消**，取消不会弹出错误通知。

未打开页面直接触发生成时，完成结果会保存在插件进程的内存里，并通过 Winc 通知显示提交信息首行，同时提示点击状态栏按钮打开插件页面查看和复制。插件空闲退出后内存状态不会保留，所以后台生成完成后请尽快打开页面。

错误提示与 VS Code 版一致：没有暂存改动会提示 `no staged changes`，超时报 `timed out after Ns`，其他失败会在页面状态和通知中显示 stderr 的第一条有效错误（例如额度用尽）。日志写在插件进程的 stderr，可在 Winc 的插件日志中查看。

### 配置

Winc 的插件设置项与 VS Code 扩展配置语义一致（VS Code 中的 `opencodeCommit.*` 对应 Winc 插件设置里的下列键）：

| 设置键 | 默认值 | 说明 |
| --- | --- | --- |
| `command` | `opencode` | 可执行文件路径。Winc 找不到 `opencode` 时填绝对路径，并确保已批准对应进程权限。 |
| `args` | `run --archived` | 模型/agent 参数之前的基础参数。Winc 设置不支持数组，这里写成空格分隔的字符串（带空格的参数用引号，或写 JSON 字符串数组如 `["run", "--archived"]`）；老版本 opencode 改成 `run`。 |
| `agent` | *(空)* | `--agent` 的值，留空使用 opencode 默认 agent；用法同 VS Code 版。 |
| `model` | *(空)* | `--model` 的值，例如 `google/gemini-3.8-flash`。 |
| `instructions` | *(空)* | 附加到 prompt 的额外要求，例如「用中文」。 |
| `maxDiffChars` | `60000` | 发给模型的 diff 字符上限，最小 `1000`，超出截断。 |
| `timeoutSeconds` | `120` | 生成超时秒数，最小 `5`。Winc 单次 `winc/run` 上限为 `600` 秒，设置更大时按 `600` 处理。 |

CLI 调用契约不变：先放 `args` 的基础参数，再按需追加 `--agent`、`--model`，prompt 通过 stdin 发送，stdout 为提交信息。候选可执行文件回退逻辑与 VS Code 版一致，但 Winc 的权限拒绝不会被当作「找不到程序」而尝试下一个候选；只有程序无法启动（`-32007`）才会尝试下一个候选。

### 目录

- `winc/plugin.json`：插件清单（设置、页面、状态栏按钮、菜单和快捷键）
- `winc/main.py`：JSON-RPC 主进程、页面渲染、生成流程和剪贴板复制
- `winc/core.py`：与 `extension.js` 对应的纯逻辑（配置、提示词、清理、错误格式化等）
- `winc/locales/`：中英文界面和清单文案
- `winc/tests/test_plugin.py`：不依赖 Winc 宿主的插件测试
- `winc/OVERVIEW.md`：英文插件简介

## 开发

```sh
node scripts/smoke-test.js
python3 -m unittest discover -s winc/tests -p 'test_*.py' -v
winc plugin check winc
```

> 原 VS Code 扩展的安装和打包流程不变；`.vscodeignore` 已排除 `winc/**`，打包 VSIX 时不会带上 Winc 插件。
