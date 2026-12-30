# 客户端登记与自动更新

## 安装

```bash
pip install 'cleararch[mcp]' && cleararch install   # PyPI
npx cleararch install                               # npm（需要 Python 3.10+）
python3 install.py                                  # 源码目录或解压后的发布包
```

安装器做这些事：

1. 把当前版本复制到用户目录（macOS/Linux：`~/.local/share/cleararch`，Windows：`%LOCALAPPDATA%\cleararch`，可用 `CLEARARCH_HOME` 改）。
2. 运行安装器的 Python 已有 MCP SDK 时直接用它（如 `pip install 'cleararch[mcp]'`）；否则建一个私有虚拟环境并安装 `mcp==2.3.0`，首次需要联网，会先提示。也可用 `--python` 指定。
3. 写入固定的启动器 `cleararch-launcher.py` 和命令 `bin/cleararch`。
4. 检测本机已安装的客户端，把 MCP 服务登记到它们的用户级配置中。修改前备份为 `<文件>.cleararch-backup-<时间>`，只替换 cleararch 自己写的条目，遇到别人写的同名条目或无法解析的文件时跳过并提示。

5. 把使用说明写进 Claude Code、Codex、Gemini CLI、Kiro 的用户级指引文件，用 `<!-- cleararch:begin -->` 标记包住，修改前备份，卸载时移除。

登记完成后重启 agent，cleararch 的工具就会出现，agent 在任何项目里都会按指引调用它。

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

已启用自动更新的受管版本在激活后首次返回检查或上下文结果时核对接入指引。仅更新当前安装器登记、且内容仍匹配本地旧版模板的 ClearArch 标记区，先备份并保留其他内容。已删除、已定制的区块和其他安装的登记不会被替换。客户端在新会话加载更新后的指引。

- 安装器管理的 MCP 服务默认在启动时检查更新，持续运行时每 10 分钟检查一次。正常检查结果可在本机复用 10 分钟。后台检查不依赖项目的 `AGENTS.md`，也不要求 AI 调用工具。
- 取各渠道中最新的版本；同一版本优先从 PyPI 下载，失败（网络、校验）时依次换 npm、GitHub。
- 每个渠道都校验官方公布的摘要：PyPI wheel 的 SHA-256、npm 的 `integrity`（SHA-512）、GitHub 资产的 SHA-256；再检查包内路径、必需文件和版本号，拒绝链接和越界路径。
- 校验通过后，新版放入 `versions/<版本>/`。服务保留客户端连接，启动新的 MCP 工作进程并检查它能否完成当前连接的握手或服务发现。已接收的请求在旧进程中完成，随后切换 `current.json` 和工作进程。工具请求不会被重放。其他运行中的受管服务也会检测本机版本变化。无需重启编辑器或修改客户端配置。
- 检查、安装或启动失败时，当前服务继续工作，错误写入标准错误流并随工具结果返回。后台约 30 秒后重试。仅检查发现新版或更新失败都不会阻止后续安装。
- 已运行的旧版服务没有自动重启能力。首次安装含此功能的版本后，需要重新连接一次 MCP。之后的自动切换只重启 ClearArch 的工作进程。
- 从源码目录或 pip 安装的副本运行时不改动代码，只提示有新版。
- `cleararch update` 立即检查并安装，`cleararch update --check-only` 只检查。结果列出各渠道的版本，查询失败的渠道和原因列在 `errors` 里。
- 关闭：环境变量 `CLEARARCH_NO_UPDATE=1`；或在 `<home>/updates.json` 中写 `{"auto": false}`（只提示）、`{"sources": ["github"]}`（只用指定渠道）。

## 发布新版（维护者）

日常只需要改 GitHub 上的代码：

1. 修改 `cleararch/domain/version.py` 的 `__version__` 和 `pyproject.toml` 的 `version`，提交并推送。
2. 推送标签 `v<版本>`。`.github/workflows/release.yml` 运行测试，打包后同时发布到 GitHub Releases、PyPI（`cleararch`）和 npm（`cleararch`）。

PyPI 和 npm 用可信发布（OIDC），仓库里不存放令牌。首次发布前需要在两个网站各配置一次：

- PyPI：在 <https://pypi.org/manage/account/publishing/> 添加待定发布者，项目名 `cleararch`，仓库 `Keye3Tuido/clear-arch-mcp`，工作流 `release.yml`，环境 `pypi`。
- npm：注册账号后首次手动发布一次（未配置前，发布流程会跳过 npm），然后在仓库设置中把变量 `NPM_PUBLISH` 设为 `true`。具体是：首次手动发布一次（`npm publish ./dist/npm --access public`，需先 `npm login`），然后在 npm 的包设置页添加可信发布者，仓库同上，工作流 `release.yml`，环境 `npm`。
