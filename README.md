# clear-archcheck

让 AI agent 写代码、改代码时遵守项目的分层架构。它检查源码依赖是否越层、是否有循环、是否引用了内层不该用的库，计算组件的稳定性和抽象度指标，并把问题连同文件、行号和修复建议交给 AI 或人。

- **不绑定 agent**：通过 `AGENTS.md`、本地 stdio MCP 服务和命令行三种通用方式接入，任何支持其中一种的 agent 都能用。
- **只有一个强制点**：git pre-commit hook，人和任何 agent 提交时都会检查。
- **只报告新问题**：接入时记录基线，已有违规不会阻断提交。
- **语言插件化**：核心不认识任何语言，各语言通过子进程和 JSON 协议提供依赖图。
- **核心零依赖**：只用 Python 3.10+ 标准库。MCP 服务是可选功能。

> 当前状态：0.1.0 预览版，通过 GitHub Releases 发布，尚未发布到 PyPI。核心、CLI、pre-commit hook、MCP 服务以及 C、C++、Python、Java、JavaScript、TypeScript 六个内置语言插件已实现并有测试。其他语言可按[插件协议](docs/plugins.md)自行编写。`archcheck init` 尚未实现，需要手写 `arch.yml`。

## 安装

推荐的用户级安装，会自动登记到本机已安装的 agent（Claude Code、Codex、Gemini CLI、Cursor、Kiro、Windsurf、Claude Desktop），之后每次会话启动时自动检查并安装新版：

```bash
git clone https://github.com/Keye3Tuido/clear-arch-mcp.git
python3 clear-arch-mcp/install.py
```

详见 [docs/clients.md](docs/clients.md)。也可以作为普通 Python 包从源码安装：

```bash
cd clear-arch-mcp
pip install -e '.[mcp]'      # 不需要 MCP 服务时去掉 [mcp]
```

安装后提供 `archcheck` 命令，也可以用 `python -m archcheck`。

## 快速开始

1. 在项目根目录写 `arch.yml`，从内到外列出各层，并把每个源码目录登记为组件：

   ```yaml
   version: 1
   languages: [python]          # 内置：c、cpp、python、java、javascript、typescript；省略时按文件类型自动识别
   layers: [entities, usecases, adapters, frameworks, main]
   components:
     - { name: order-entities, layer: entities, path: src/order/entities }
     - { name: order-usecases, layer: usecases, path: src/order/usecases, public: src/order/usecases/api }
     - { name: order-web,      layer: adapters, path: src/order/web }
     - { name: app-main,       layer: main,     path: src/main }
   forbidden:
     entities: ["sqlite3*", "requests"]
     usecases: ["sqlite3*", "requests"]
   ```

   完整字段见 [docs/workflow.md](docs/workflow.md#2-架构配置示例)。

2. 记录现有违规作为基线（由人运行，并提交生成的 `.archcheck/baseline.json`）：

   ```bash
   archcheck baseline
   ```

3. 安装 pre-commit hook，并在 `AGENTS.md` 中写入给 agent 的规则摘要：

   ```bash
   archcheck setup
   ```

   已有自己的 pre-commit hook，或使用 husky、lefthook 等 hook 管理工具时，`setup` 不会覆盖它们，而是打印要加入的命令。

4. 用 `install.py` 安装时 MCP 服务已自动登记。其他客户端可用 `archcheck install --config <文件>`，或手动登记：

   ```json
   { "command": "archcheck", "args": ["mcp"] }
   ```

## 命令

| 命令 | 作用 |
|---|---|
| `archcheck context [路径...]` | 查询路径所属的层和组件、可依赖的范围、公开入口和禁止库 |
| `archcheck can-depend <文件> <目标...>` | 新增依赖前预检，目标可以是项目路径或库名 |
| `archcheck check` | 检查改动，只报告基线外的新问题。`--scope changed\|staged\|files\|full`；`--include` 默认 `deps,cycles`，可加 `metrics` |
| `archcheck metrics` | 组件的 Fan-in、Fan-out、I、A、D 和区域判断；`--save <版本>` 保存，`--compare-to <版本>` 比较 |
| `archcheck baseline` | 记录当前全部违规为基线 |
| `archcheck exception list\|approve\|reject` | 由人处理 agent 提交的例外申请 |
| `archcheck setup` | 安装 pre-commit hook，写入 `AGENTS.md` 片段 |
| `archcheck mcp` | 启动本地 stdio MCP 服务（启动时后台检查新版） |
| `archcheck install` / `uninstall` / `status` | 用户级安装、登记到 agent、查看状态 |
| `archcheck update` | 立即检查并安装新版 |

输出格式用 `--format text|agent|json` 选择。退出码：0 通过，1 有阻断项，2 配置或工具错误。

## MCP 服务

| 工具 | 只读 | 作用 |
|---|---|---|
| `arch_context` | 是 | 同 `archcheck context` |
| `arch_can_depend` | 是 | 同 `archcheck can-depend`，目标可以按源码里的写法传入（include、别名、相对路径、点分模块名） |
| `arch_check` | 是 | 同 `archcheck check`，`blocking` 为空才算通过 |
| `arch_metrics` | 是 | 同 `archcheck metrics`，不保存历史 |
| `arch_rule` | 是 | 按编号或分组查规则 |
| `arch_request_exception` | 否 | 只写例外申请文件，人批准后才生效 |

另有资源 `archcheck://rules`、`archcheck://rules/{编号}` 和提示 `arch_self_review`。每个工具都要求传入绝对路径 `project_root`，服务不保存状态、不收集使用数据。唯一的联网行为是启动时查询 GitHub Releases 的新版本，可用 `ARCHCHECK_NO_UPDATE=1` 关闭。设计说明见 [docs/mcp.md](docs/mcp.md)。

## 规则

[docs/architecture-rules.md](docs/architecture-rules.md) 列出全部规则，每条规则都有编号和检查方式（阻断、告警、指标、自查、评审）。目前由核心自动检查的规则：

- STR-04：源码文件必须属于某个已登记的组件。
- DEP-01：依赖只能从外层指向内层。
- DEP-02：组件之间、以及同一组件内不同目录之间不能有依赖环（默认检查，每个环报告一条，列出环上的依赖）。
- DEP-05：内层不能引用禁止的库。
- DEP-08：跨组件只能使用对方的公开入口。
- TST-01：生产代码不能依赖测试代码（测试路径在 `arch.yml` 的 `tests` 中配置）。
- DEP-04：内层不能直接创建外层的类（`new X()`、Python 中调用导入的类）。
- DEP-10：内层不能继承或使用禁止库中的框架基类、注解或装饰器。
- MET-01、03、05、06：稳定依赖、主序列距离、痛苦区和无用区（`--include metrics`，默认告警）。
- EXC-01：例外过期后重新阻断。

其余规则由语言插件的 `checks` 实现，或由 agent 在交付前自查。规则的严重程度可在 `arch.yml` 的 `rules` 中按编号调整。

## 文档

- [docs/workflow.md](docs/workflow.md)：AI 编码时的检查流程、pre-commit、CI 和接入步骤
- [docs/mcp.md](docs/mcp.md)：MCP 服务设计
- [docs/clients.md](docs/clients.md)：安装、客户端登记和自动更新
- [docs/plugins.md](docs/plugins.md)：语言插件目录结构和协议
- [docs/architecture-rules.md](docs/architecture-rules.md)：规则全文
- [docs/sources.md](docs/sources.md)：来源、版权说明和贡献约定

## 开发

```bash
python -m unittest discover -s tests -t .
```

未安装 MCP SDK 时，MCP 相关测试会被跳过。修改 `docs/architecture-rules.md` 后，需要同步复制到 `archcheck/data/`，测试会检查两者是否一致。

## 来源与许可

规则思想参考 Robert C. Martin 的 *Clean Architecture*（2017）。本项目的文字、规则、代码和示例均为独立编写，不包含书中原文、译文、图表或示例，与原书作者和出版社无关联。详见 [docs/sources.md](docs/sources.md)。

本项目以 [MIT 许可](LICENSE) 发布。
