# 客户端登记与自动更新

## 安装

```bash
python3 install.py          # 在源码目录或解压后的发布包中运行
```

安装器做这些事：

1. 把当前版本复制到用户目录（macOS/Linux：`~/.local/share/cleararch`，Windows：`%LOCALAPPDATA%\cleararch`，可用 `CLEARARCH_HOME` 改）。
2. 建一个私有虚拟环境并安装 `mcp==2.3.0`；已有装好 SDK 的 Python 时可用 `--python` 指定。
3. 写入固定的启动器 `cleararch-launcher.py` 和命令 `bin/cleararch`。
4. 检测本机已安装的客户端，把 MCP 服务登记到它们的用户级配置中。修改前备份为 `<文件>.cleararch-backup-<时间>`，只替换 cleararch 自己写的条目，遇到别人写的同名条目或无法解析的文件时跳过并提示。

登记完成后重启 agent，cleararch 的工具就会出现。

| 客户端 | 配置文件 | 格式 |
|---|---|---|
| Claude Code | `~/.claude.json` | JSON `mcpServers` |
| Codex | `~/.codex/config.toml` | TOML `[mcp_servers.cleararch]` |
| Gemini CLI | `~/.gemini/settings.json` | JSON `mcpServers` |
| Cursor | `~/.cursor/mcp.json` | JSON `mcpServers` |
| Kiro | `~/.kiro/settings/mcp.json` | JSON `mcpServers` |
| Windsurf | `~/.codeium/windsurf/mcp_config.json` | JSON `mcpServers` |
| Claude Desktop | 应用数据目录下的 `Claude/claude_desktop_config.json` | JSON `mcpServers` |

各客户端的配置位置可能随版本变化，表中位置在实际客户端上尚未逐一验证。不在表中的客户端：

- 用 `cleararch install --config <文件>` 登记到任意 JSON（`mcpServers`）或 TOML 配置；
- 或手动填写：命令为安装输出中的 Python，参数为 `["<home>/cleararch-launcher.py", "mcp"]`。

其他命令：`cleararch install --list-clients`、`--client <名称>`（只登记指定客户端）、`--no-clients`、`cleararch uninstall [--purge]`、`cleararch status`。

## 自动更新

- MCP 服务每次启动（即 agent 开启会话）时，在后台查询 GitHub Releases 的最新版本，不阻塞工具调用。10 分钟内重复启动不再查询。
- 发现新版时下载发布包 `cleararch.zip`，校验 GitHub 公布的 SHA-256、包内路径和版本号，解压到 `versions/<版本>/`，再原子切换 `current.json`。
- 当前会话继续使用旧版；`arch_check` 和 `arch_context` 的输出会提示“已安装新版，重启 MCP 服务后生效”。下次 agent 启动服务时，启动器自动加载新版，客户端配置不需要改动。
- 从源码目录运行时不会改动代码，只提示有新版。
- `cleararch update` 立即检查并安装，`cleararch update --check-only` 只检查。
- 关闭：设置环境变量 `CLEARARCH_NO_UPDATE=1`，或在 `<home>/updates.json` 中写 `{"auto": false}`（只提示不安装）或 `{"repository": null}`（不检查）。
- GitHub 匿名请求受频率限制；被限流时，如本机已登录 `gh`，会改用 `gh api` 查询。

## 从 0.1.0（archcheck）升级

0.1.0 时本项目叫 `archcheck`，与 PyPI 上一个无关项目的 Python 包名和命令名相同，同时安装会互相覆盖，所以 0.2.0 起统一改名为 `cleararch`（PyPI 包名、Python 包、命令、MCP 服务名、资源前缀 `cleararch://`、环境变量 `CLEARARCH_*`、用户目录 `~/.local/share/cleararch`）。

已安装的 0.1.0 不需要手动处理：它的自动更新会下载 Release 中保留的旧名资产 `clear-archcheck.zip`，下次启动时自动安装 cleararch、把各客户端中的 `archcheck` 条目换成 `cleararch`（先备份），然后重启 agent 即可。也可以直接运行新版的 `install.py`，效果相同。旧的用户目录 `~/.local/share/clear-archcheck` 可在确认无误后删除。项目中由 0.1.0 写入的 pre-commit hook 需要重新运行 `cleararch setup` 更新。

## 发布新版（维护者）

1. 修改 `cleararch/__init__.py` 的 `__version__`。
2. 推送标签 `v<版本>`。`.github/workflows/release.yml` 运行测试、用 `scripts/build_release.py` 打包并创建 Release，附带 `cleararch.zip` 和给 0.1.0 安装用的 `clear-archcheck.zip`。
