# cleararch

让 AI agent 写代码、改代码时遵守项目的分层架构。它检查源码依赖是否越层、是否有循环、是否引用了内层不该用的库，计算组件的稳定性和抽象度指标，并把问题连同文件、行号和修复建议交给 AI 或人。

- **不绑定 agent**：通过 `AGENTS.md`、本地 stdio MCP 服务和命令行三种通用方式接入，任何支持其中一种的 agent 都能用。
- **只有一个强制点**：git pre-commit hook，人和任何 agent 提交时都会检查。
- **先看依赖事实**：`context` 和 `check` 展示源码依赖、循环、未覆盖文件和子模块风险。即使把所有组件设成同一层，也能看到哪些依赖没有受到分层约束。
- **区分新增和遗留问题**：每次检查都报告仍存在的问题，基线中的违规默认不阻断提交。
- **语言插件化**：核心不认识任何语言，各语言通过子进程和 JSON 协议提供依赖图。
- **核心零依赖**：只用 Python 3.10+ 标准库。MCP 服务是可选功能。

> 当前版本：1.0.0，通过 GitHub Releases、PyPI 和 npm 发布。核心、CLI、pre-commit hook、MCP 服务以及 C、C++、Python、Java、JavaScript、TypeScript、Swift 七个内置语言插件已实现并有测试。Swift 目前检查模块导入、类型声明和部分代码指标，无法解析隐式跨文件类型引用。其他语言可按[插件协议](docs/plugins.md)自行编写。项目里没有 `arch.yml` 时，cleararch 在第一次被调用时自动扫描并生成，之后随源码目录自动维护，不需要手动执行任何命令。

工作区新增 [Shell 适配](docs/plugins.md#shell)，可静态检查 `.sh`、`.bash` 和 `.zsh` 文件的脚本依赖。已发布的 1.0.0 不含此插件。

## 安装

推荐的用户级安装，会自动登记到本机已安装的 agent（Claude Code、Codex、Gemini CLI、Cursor、Kiro、Windsurf、Claude Desktop），之后每次会话启动时自动检查并安装新版：

```bash
git clone https://github.com/Keye3Tuido/clear-arch-mcp.git
python3 clear-arch-mcp/install.py
```

也可以从 PyPI 或 npm 安装（需要 Python 3.10+），再运行 `cleararch install` 登记到 agent：

```bash
pip install 'cleararch[mcp]' && cleararch install
```

```bash
npx cleararch install
```

详见 [docs/clients.md](docs/clients.md)。也可以作为普通 Python 包从源码安装：

```bash
cd clear-arch-mcp
pip install -e '.[mcp]'      # 不需要 MCP 服务时去掉 [mcp]
```

安装后提供 `cleararch` 命令，也可以用 `python -m cleararch`。

## 快速开始

安装一次后，所有项目自动生效，不需要在项目里运行任何命令：

1. agent 第一次在某个项目里调用 cleararch 工具时，cleararch 扫描源码，按目录名推断分层，生成 `arch.yml`，并把已有问题记入基线 `.cleararch/baseline.json`。
2. 之后每次调用都会核对源码目录：新目录自动登记为组件，没有源码的目录自动移除。
3. 推断出的分层在确认前只告警、不阻断。agent 用 `arch_context` 查看分层，用 `arch_layout` 修正某个组件的层、标记测试目录（`tests`，cleararch 不按名称猜测试代码）或确认整个分层；确认后越层依赖开始阻断，没有层的组件里的代码也会阻断（STR-04）。
4. 安装器把使用说明写进各 agent 的全局指引文件（如 `~/.claude/CLAUDE.md`、`~/.codex/AGENTS.md`），agent 在任何项目里都会按说明调用 cleararch。

检查发现阻断项时，AI 先核实来源。只对本次引入、与任务直接相关且无需改变架构就能安全处理的问题自主修复并复检。其余阻断项交由用户决定，不受影响的工作继续。对于非阻断告警，AI 会向用户说明位置、潜在影响和建议，是否调整由用户决定。详见[处理规则](docs/workflow.md#44-任务结束前检查)。

接入 ClearArch 的项目默认将 `arch.yml` 和 `.cleararch/` 随代码提交，包括基线 `baseline.json`、创建状态 `state.json`、分层记录 `layout-log.jsonl`、复核决定 `decisions.jsonl` 和历史归档 `archive/`。运行锁 `.cleararch/arch.lock` 由工具自动忽略。项目另有约定时，遵循项目约定。ClearArch 自身仓库将整个 `.cleararch/` 保留在本地，不纳入 Git。

架构评估文档 `docs/adr/architecture-assessment.md` 最多 16 KiB。决策和分层日志每卷最多 64 KiB。日常 MCP 检查逐条列出告警证据，重复告警也会显示，默认不改写 ADR。用 `refresh_adr: true` 更新快照，或用 `full_assessment: true` 查看完整规则明细。查找相关代码时可给 `arch_context` 传入 `query` 标识符。详见[记录与复核](docs/mcp.md#33-arch_check)。

为防止 agent 掩盖自己引入的问题，自动重建基线时只接受已提交且未改动的文件中的问题；确认分层时，只接受 `arch.yml` 创建前就存在的问题；会让未提交文件中的问题消失的分层或公开入口修改会被拒绝。

**是否达标不依赖动态维护的状态。** 每次 `arch_check` 的结果里都有一个 `standard` 字段：它对整个项目做全量检查，不使用基线，把未确认的分层也按已确认处理，回答"项目现在是否满足全部规则"。即使有人绕过 MCP 和 pre-commit 直接提交，它也能发现：

- 基线里的问题算作未偿还的债务，不算达标；
- 根据 git 历史（添加 `arch.yml` 的提交和当时提交的基线）找出事后才加进基线、且对应代码也是事后改的条目；
- `arch.yml` 或基线在 cleararch 之外被修改；
- `arch.yml` 中削弱规则的修改：调整层顺序、删掉禁止库、删掉仍有源码的组件、放宽公开入口、关闭自动维护、降低规则级别、新增忽略规则，以及会掩盖现有问题的改层。比对对象是 git 中每个已提交版本和工作区版本，不信任仓库里的任何记录文件；
- 判断时不使用 `arch.yml` 里的例外、降级规则和自定义忽略规则；被例外覆盖的问题单独列出，不算达标；
- 还没有分层的组件（`unclassified`）不算达标，因为层规则检查不到它们。

CI 中可用 `cleararch check --require-standard`，不达标即失败。

手写的 `arch.yml`（没有 `auto: true`）不会被自动修改。完整字段见 [docs/workflow.md](docs/workflow.md#2-架构配置示例)。可选：在项目里运行 `cleararch setup` 安装 pre-commit hook，提交时强制检查。

## 命令

| 命令 | 作用 |
|---|---|
| `cleararch context [路径...]` | 查询路径所属的层和组件、可依赖的范围、公开入口和禁止库 |
| `cleararch can-depend <文件> <目标...>` | 新增依赖前预检，目标可以是项目路径或库名 |
| `cleararch check` | 检查改动并列出全项目中仍存在的问题。`--scope changed\|staged\|files\|full`；`--include` 默认 `deps,cycles`，可加 `metrics` |
| `cleararch metrics` | 组件的 Fan-in、Fan-out、I、A、D 和区域判断；`--save <版本>` 保存，`--compare-to <版本>` 比较 |
| `cleararch baseline` | 记录当前全部违规为基线 |
| `cleararch exception list\|approve\|reject` | 由人处理 agent 提交的例外申请 |
| `cleararch setup` | 安装 pre-commit hook，写入 `AGENTS.md` 片段 |
| `cleararch plugins` | 查看用户目录、项目信任状态和生效的[语言插件](docs/plugins.md#自定义插件)。用 `plugins trust` 授权当前项目，用 `plugins untrust` 撤销。 |
| `cleararch mcp` | 启动本地 stdio MCP 服务。通过安装器安装后，默认在后台检查、安装新版并自动重启服务，客户端连接保持打开。详见[自动更新](docs/clients.md#自动更新)。 |
| `cleararch install` / `uninstall` / `status` | 用户级安装、登记到 agent、查看状态 |
| `cleararch update` | 立即检查并安装新版 |

输出格式用 `--format text|agent|json` 选择。退出码：0 通过，1 有阻断项，2 配置或工具错误。

## MCP 服务

| 工具 | 只读 | 作用 |
|---|---|---|
| `arch_context` | 是 | 同 `cleararch context` |
| `arch_can_depend` | 是 | 同 `cleararch can-depend`，目标可以按源码里的写法传入（include、别名、相对路径、点分模块名） |
| `arch_check` | 是 | 同 `cleararch check`，`blocking` 为空才算通过 |
| `arch_metrics` | 是 | 同 `cleararch metrics`，不保存历史 |
| `arch_rule` | 是 | 按编号或分组查规则 |
| `arch_layout` | 否 | 修正推断出的组件分层或公开入口，标记测试目录，确认分层 |
| `arch_record_decision` | 否 | 记录需要语义判断的规则的结论，写入 ADR |
| `arch_request_exception` | 否 | 只写例外申请文件，人批准后才生效 |

另有资源 `cleararch://rules`、`cleararch://rules/{编号}` 和提示 `arch_self_review`。每个工具都要求传入绝对路径 `project_root`，服务使用本地缓存，不收集使用数据。唯一的联网行为是启动时按 PyPI、npm、GitHub Releases 的顺序查询新版本，可用 `CLEARARCH_NO_UPDATE=1` 关闭。设计说明见 [docs/mcp.md](docs/mcp.md)。

## 规则

[docs/architecture-rules.md](docs/architecture-rules.md) 列出全部规则，每条规则都有编号和检查方式（阻断、告警、指标、自查、评审）。目前由核心自动检查的规则：

- STR-04：源码文件必须属于某个有层的组件（unclassified 组件里的代码在确认分层后阻断）。
- DEP-01：依赖只能从外层指向内层。
- DEP-02：组件之间、以及同一组件内不同目录之间不能有依赖环（默认检查，每个环报告一条，列出环上的依赖）。
- DEP-05：内层不能引用禁止的库；Python 内层不能直接调用 `open()` 或读取环境变量。
- DEP-08：跨组件只能使用对方的公开入口。
- TST-01：生产代码不能依赖测试代码（测试路径由 agent 用 `arch_layout` 写进 `arch.yml` 的 `tests`，不按名称推断）。
- DEP-04：内层不能直接创建外层的类（`new X()`、Python 中调用导入的类）。
- DEP-10：内层不能继承或使用禁止库中的框架基类、注解或装饰器。
- MET-01、03、05、06：稳定依赖、主序列距离、痛苦区和无用区。默认评估会提示风险，`--include deps,cycles,metrics` 另外显示组件表并按配置执行指标规则。
- EXC-01：例外过期后重新阻断。

其余规则由语言插件的 `checks` 实现，或由 agent 在交付前自查。规则的严重程度可在 `arch.yml` 的 `rules` 中按编号调整。

## 文档

- [docs/how-it-works.md](docs/how-it-works.md)：工作原理：什么时候生效、对什么项目、检查范围、用哪些检查评估、哪些规则不自动检查及原因
- [docs/workflow.md](docs/workflow.md)：AI 编码时的检查流程、pre-commit、CI 和接入步骤
- [docs/mcp.md](docs/mcp.md)：MCP 服务设计
- [docs/clients.md](docs/clients.md)：安装、客户端登记和自动更新
- [docs/plugins.md](docs/plugins.md)：语言插件目录结构和协议
- [docs/architecture-rules.md](docs/architecture-rules.md)：规则全文
- [docs/sources.md](docs/sources.md)：来源、版权说明和贡献约定

## 开发

开发 ClearArch 本身时，无需对本仓库运行架构检查。需要验证检查行为时，可使用临时项目运行测试。本仓库自检生成的配置、记录和报告仅供开发使用，发布时排除。

```bash
python -m unittest discover -s tests -t .
```

未安装 MCP SDK 时，MCP 相关测试会被跳过。修改 `docs/architecture-rules.md` 后，需要同步复制到 `cleararch/data/`，测试会检查两者是否一致。

## 来源与许可

规则思想参考 Robert C. Martin 的 *Clean Architecture*（2017）。本项目的文字、规则、代码和示例均为独立编写，不包含书中原文、译文、图表或示例，与原书作者和出版社无关联。详见 [docs/sources.md](docs/sources.md)。

本项目以 [MIT 许可](LICENSE) 发布。
