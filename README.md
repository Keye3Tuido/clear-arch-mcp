# cleararch

ClearArch 帮助 Agent 维护代码和知识文档的依赖关系。它检查分层、依赖环和禁止使用的库，计算组件指标，给出问题位置、影响范围和修复建议。

- **不绑定 agent**：通过 `AGENTS.md`、本地 stdio MCP 服务和命令行三种通用方式接入，任何支持其中一种的 agent 都能用。
- **只有一个强制点**：git pre-commit hook，人和任何 agent 提交时都会检查。
- **先看依赖事实**：`context` 和 `check` 展示源码依赖、循环、未覆盖文件和子模块风险。即使把所有组件设成同一层，也能看到哪些依赖没有受到分层约束。
- **区分新增和遗留问题**：每次检查都报告仍存在的问题，基线中的违规默认不阻断提交。
- 语言插件通过子进程和 JSON 协议提供依赖、声明和文档事实。核心在项目内解析跨语言关系。
- **核心零依赖**：只用 Python 3.10+ 标准库。MCP 服务是可选功能。

内置代码插件覆盖 C、C++、Python、Java、JavaScript、TypeScript 和 Swift。Swift 支持模块导入、类型声明和部分代码指标，隐式跨文件类型引用仍需核对。其他语言可按[插件协议](docs/plugins.md)扩展。

### 维护知识文档

本分支提供 [Arch4Docs](docs/arch4docs.md)。修改需求、实现或知识库时，当前 Agent 默认核对相关文档约束，并一并维护受影响的说明与示例。直接编辑 Markdown、纯文本和附件即可。只有明确的依赖和经核实的语义关系参与依赖检查。

试用 Arch4Docs 时请从本分支源码启动 `python -m cleararch mcp`。以下发布包的安装说明适用于已发布版本。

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

| 工具 | 可能写入 | 作用 |
|---|---|---|
| `arch_context` | 项目配置 | 定位声明、调用方、文档单元及反向影响 |
| `arch_can_depend` | 项目配置 | 批量预检拟引入的依赖 |
| `arch_check` | 配置、指标、评估报告 | 检查指定范围，同时评估全项目 |
| `arch_metrics` | 项目配置 | 查看组件指标 |
| `arch_rule` | 无 | 按编号或分组查规则 |
| `arch_layout` | 布局与登记记录 | 维护组件、公开入口和测试目录 |
| `arch_record_decision` | 决策日志 | 记录复核结论和具体文档关系 |
| `arch_request_exception` | 申请文件 | 提交例外申请，人工批准后生效 |
| `arch_organize` | 配置，执行时写文档 | 预览局部整理，核对后更新原件或导出副本 |

服务提供规则资源 `cleararch://rules`、`cleararch://rules/{编号}` 和提示 `arch_self_review`、`arch4docs`。操作项目时传入绝对路径 `project_root`。本地服务使用进程缓存，版本检查可用 `CLEARARCH_NO_UPDATE=1` 关闭。详见 [MCP 服务](docs/mcp.md)。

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

- [Arch4Docs 使用指南](docs/arch4docs.md) 涵盖知识文档的整理、依赖分析、变更复核与成本验证。
- [docs/how-it-works.md](docs/how-it-works.md) 介绍项目发现、检查范围和规则评估依据。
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

未安装 MCP SDK 时，MCP 相关测试会被跳过。修改 `docs/architecture-rules.md` 或 `docs/sources.md` 后，将对应文件同步到 `cleararch/data/`。测试会检查打包副本与文档是否一致。

## 来源与许可

规则思想参考 Robert C. Martin 的 *Clean Architecture*（2017）。本项目的文字、规则、代码和示例均为独立编写，不包含书中原文、译文、图表或示例，与原书作者和出版社无关联。详见 [docs/sources.md](docs/sources.md)。

本项目以 [MIT 许可](LICENSE) 发布。

### Arch4Docs 的设计参考

下表将设计思路对应到查阅过的上游实现和许可证。Arch4Docs 用自己的文档图和变更分析逻辑实现这些功能，运行时不依赖这五个项目。许可栏仅说明所链接版本的上游许可。复用上游源码、文档或示例时，需另行核对相应文件的许可、版权声明和署名要求。

| 项目与版本 | 借鉴范围 | 上游许可 |
| --- | --- | --- |
| [Sphinx 9.2.0](https://github.com/sphinx-doc/sphinx/blob/v9.2.0/sphinx/environment/collectors/asset.py) | 跟踪图片和下载资源。附件替换后，定位需要复核的图注和下载说明。 | [BSD-2-Clause](https://github.com/sphinx-doc/sphinx/blob/v9.2.0/LICENSE.rst) |
| [MkDocs bb7e8b6](https://github.com/mkdocs/mkdocs/blob/bb7e8b62185b11d9f59bb7f50b13c15134f62f8a/mkdocs/structure/pages.py) | 校验页内链接时识别 HTML 元素的 `id` 和旧式 `a` 元素的 `name`。 | [BSD-2-Clause](https://github.com/mkdocs/mkdocs/blob/bb7e8b62185b11d9f59bb7f50b13c15134f62f8a/LICENSE) |
| [DocLang 446b21e](https://github.com/doclang-project/doclang/blob/446b21eafead62948a2dc01a8e3eb77b4b4d8a03/doclang/validation.py) | 分层校验。写入缓存或生成整理预览前，先核对文件身份、内容摘要和段落范围。 | [Apache-2.0](https://github.com/doclang-project/doclang/blob/446b21eafead62948a2dc01a8e3eb77b4b4d8a03/LICENSE) |
| [Evidoc 6cf98b9](https://github.com/handong66/Evidoc/blob/6cf98b9899f02f0a83631d0cd4cfade2b2eade33/packages/core/src/detectors.ts) | 用仓库事实核对文档中的路径。源码改动后，按完整路径定位引用它的说明。 | [MIT](https://github.com/handong66/Evidoc/blob/6cf98b9899f02f0a83631d0cd4cfade2b2eade33/LICENSE) |
| [Driftlock 7b26589](https://github.com/KairosSignal/driftlock-agent-docs/blob/7b26589164e0cdc487f9208e5cf47da9da6a63c3/driftlock_next/impact.py) | 区分影响证据与检查覆盖范围。示例扫描达到上限时，明确提示还有内容未经核验。 | [MIT](https://github.com/KairosSignal/driftlock-agent-docs/blob/7b26589164e0cdc487f9208e5cf47da9da6a63c3/LICENSE) |

可在本仓库核对这些设计的实现。DocLang 的分层校验思路对应[插件结果校验](cleararch/infra/plugins.py)。Evidoc 的路径核对和 Driftlock 的覆盖范围提示分别对应[手册定位](cleararch/core/navigation.py)中的 `source_path` 和 `example_budget`。前者给出复核位置，后者说明扫描尚未覆盖全部候选，不能把空结果视为全部通过。

### Arch4Docs 的测试语料

[依赖版本与支持列表复测](docs/arch4docs.md#依赖版本与支持列表复测) 使用 Encode OSS Ltd 的 [Django REST framework 977d764d](https://github.com/encode/django-rest-framework/commit/977d764dcfb29179d8153a9c49f372097c892400)（[BSD-3-Clause](https://github.com/encode/django-rest-framework/blob/977d764dcfb29179d8153a9c49f372097c892400/LICENSE.md)） 及父版本。Python 3.11 以上将 `ARCH4DOCS_HISTORY` 指向包含 `django-rest-framework` 克隆的目录，运行 `python -m unittest -v tests.test_arch4docs_corpus.HistoricalChanges -k drf_project_requirement`。专项只读项目清单、README 和文档首页。另在隔离副本用 Samuel Colvin 等贡献者的 [Pydantic Settings e4191877](https://github.com/pydantic/pydantic-settings/commit/e4191877f2954d7b9857a407c8bacb3958940818)（[MIT](https://github.com/pydantic/pydantic-settings/blob/e4191877f2954d7b9857a407c8bacb3958940818/LICENSE)）、Sebastián Ramírez 的 [SQLModel 9e0667e1](https://github.com/fastapi/sqlmodel/commit/9e0667e1d385700d8a0a659d8d2c68a0f52e142f)（[MIT](https://github.com/fastapi/sqlmodel/blob/9e0667e1d385700d8a0a659d8d2c68a0f52e142f/LICENSE)）、[Typer a0c42abb](https://github.com/fastapi/typer/commit/a0c42abb5c0e740b3d297de64ae11f67fb6295d4)（[MIT](https://github.com/fastapi/typer/blob/a0c42abb5c0e740b3d297de64ae11f67fb6295d4/LICENSE)） 及各自父版本做整仓对照。所有比对均从本地 Git 取材，不执行或分发上游代码及手册。

[本地测试环境与贡献指南复测](docs/arch4docs.md#本地测试环境与贡献指南复测) 使用 Sebastián Ramírez 的 [SQLModel 8da92357](https://github.com/fastapi/sqlmodel/commit/8da92357f55f1295c4e39072263106f5122ee34d)（[MIT](https://github.com/fastapi/sqlmodel/blob/8da92357f55f1295c4e39072263106f5122ee34d/LICENSE)）和 Encode OSS Ltd 的 [Django REST framework edba7ad](https://github.com/encode/django-rest-framework/commit/edba7ad774bf25c39a4e238053f459c718ec2ee3)（[BSD-3-Clause](https://github.com/encode/django-rest-framework/blob/edba7ad774bf25c39a4e238053f459c718ec2ee3/LICENSE.md)）及其父版本。将 `ARCH4DOCS_HISTORY` 指向含 `sqlmodel` 和 `django-rest-framework` 克隆的目录，运行 `python -m unittest -v tests.test_arch4docs_corpus.HistoricalChanges -k test_setup`。缺少对应仓库时该例跳过。专项测试仅从本地 Git 读取相关指南、配置和测试入口，在临时目录比对。未运行或分发上游代码、配置或文档。

[环境变量与命令行优先级复测](docs/arch4docs.md#环境变量与命令行优先级复测) 使用 Sindre Sorhus 的 Chalk [e912931](https://github.com/chalk/chalk/commit/e91293130c7d642c7b91152c3c942743a3b910a7)、[96a79b9](https://github.com/chalk/chalk/commit/96a79b9fd859b1d0b9e2d2a6ea53803262f22a7f) 及父版本（[MIT](https://github.com/chalk/chalk/blob/e91293130c7d642c7b91152c3c942743a3b910a7/license)）。将 `ARCH4DOCS_HISTORY` 指向包含 `chalk` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k chalk_input_precedence`。专项测试从本地 Git 读取一页手册和一份测试，整仓对照沿用下列第十二至十四批的固定版本及许可。只在隔离副本比较，未运行或分发上游程序、测试和文档。

[Python 版本示例复测](docs/arch4docs.md#python-版本示例复测) 使用 Sebastián Ramírez 的 SQLModel [ede8dd06](https://github.com/fastapi/sqlmodel/commit/ede8dd062d96310d50fc8c1216dbc85e6029cafb)、[92af0749](https://github.com/fastapi/sqlmodel/commit/92af0749e4a83e1efe47bbb30d4c0b815db501fb)（[MIT](https://github.com/fastapi/sqlmodel/blob/92af0749e4a83e1efe47bbb30d4c0b815db501fb/LICENSE)）和 Encode OSS Ltd 的 Django REST framework [b9687ce](https://github.com/encode/django-rest-framework/commit/b9687ce8f09b4ff599d49480d6ad5c120a6ffd50)（[BSD-3-Clause](https://github.com/encode/django-rest-framework/blob/b9687ce8f09b4ff599d49480d6ad5c120a6ffd50/LICENSE.md)）与各自父版本。将 `ARCH4DOCS_HISTORY` 指向包含 `sqlmodel` 和 `django-rest-framework` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k sqlmodel_runtime -k framework_runtime`。测试读取清单、相关源码和手册片段所在文件，另在临时副本做整仓回放。未执行或分发上游代码和文档。

[内嵌选段偏移复测](docs/arch4docs.md#内嵌选段偏移复测) 使用 Sebastián Ramírez 的 [SQLModel 8da92357](https://github.com/fastapi/sqlmodel/commit/8da92357f55f1295c4e39072263106f5122ee34d) 及父版本（[MIT](https://github.com/fastapi/sqlmodel/blob/8da92357f55f1295c4e39072263106f5122ee34d/LICENSE)）。将 `ARCH4DOCS_HISTORY` 指向包含 `sqlmodel` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k sqlmodel_include`。偏移测试只读取一页教程与三个示例，另在隔离副本比较整仓复核位置和读取成本。未执行或分发上游程序与文档。

[第十四批首次修订评测](docs/arch4docs.md#第十四批首次修订评测) 使用 Sindre Sorhus 的 [Chalk 96a79b9](https://github.com/chalk/chalk/tree/96a79b9fd859b1d0b9e2d2a6ea53803262f22a7f)（[MIT](https://github.com/chalk/chalk/blob/96a79b9fd859b1d0b9e2d2a6ea53803262f22a7f/license)）和 Sebastián Ramírez 的 [SQLModel 7122aa7](https://github.com/fastapi/sqlmodel/tree/7122aa77a962fe9d24364888511e07685f17798d)（[MIT](https://github.com/fastapi/sqlmodel/blob/7122aa77a962fe9d24364888511e07685f17798d/LICENSE)）的 Git 历史。仅在临时副本试改、解析和比较，不执行或分发上游程序与文档。将 `ARCH4DOCS_HISTORY` 指向包含 `sqlmodel` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k sqlmodel_include`，从 [92af0749](https://github.com/fastapi/sqlmodel/commit/92af0749e4a83e1efe47bbb30d4c0b815db501fb) 和父版本读取一页教程与一个改名示例，核对三处嵌入引用。

[跨操作测试复核](docs/arch4docs.md#跨操作测试复核) 使用 Sindre Sorhus 的 [Conf 473ff89](https://github.com/sindresorhus/conf/commit/473ff89e170d22e2b0e17f62925aa7094c9d1716) 和父版本（[MIT](https://github.com/sindresorhus/conf/blob/473ff89e170d22e2b0e17f62925aa7094c9d1716/license)）。将 `ARCH4DOCS_HISTORY` 指向包含 `conf` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k conf_operation_pair`。测试读取一页手册、类型声明和一份测试文件，另用本地占位文件模拟批量变更。整仓复测沿用下列第十二、十三批的固定版本与许可，仅比较本地 Git 副本，不执行或分发上游程序与手册。

[段落改写中的名称保全](docs/arch4docs.md#段落改写中的名称保全) 使用 The Fastify team 的 [Fastify 81778e13](https://github.com/fastify/fastify/commit/81778e138fe564e8e847162614e443a65f5bffa2) 和父版本（[MIT](https://github.com/fastify/fastify/blob/81778e138fe564e8e847162614e443a65f5bffa2/LICENSE)）。将 `ARCH4DOCS_HISTORY` 指向包含 `fastify` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k fastify_removed_terms`。另从下列第十、十二、十三批的六个固定版本及对应许可范围中筛查 581 次 Markdown 修改。仅在本地读取历史、构造遗漏并比较提示，未执行或分发上游程序与手册。

[Python 方法签名复测](docs/arch4docs.md#python-方法签名复测) 使用 5 Monkeys Agency AB 的 RESPX [e97b677](https://github.com/lundberg/respx/commit/e97b67756095843691951ce31fde540ce53ffaa6)（[BSD-3-Clause](https://github.com/lundberg/respx/blob/e97b67756095843691951ce31fde540ce53ffaa6/LICENSE.md)）及 Encode OSS Ltd 的 Django REST framework [bb7dcef](https://github.com/encode/django-rest-framework/commit/bb7dcef19bceae1dd43c19d5a9d9dddc75868c83)（[BSD-3-Clause](https://github.com/encode/django-rest-framework/blob/bb7dcef19bceae1dd43c19d5a9d9dddc75868c83/LICENSE.md)）与各自父版本。将 `ARCH4DOCS_HISTORY` 指向包含 `respx` 和 `django-rest-framework` 仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k method_signature`。每仓仅从 Git 读取一份实现与一页手册，未执行或分发上游程序和资料。

[列表扩充复测](docs/arch4docs.md#列表扩充复测)使用 Yargs [34d833a](https://github.com/yargs/yargs/commit/34d833aab18553aedee4b6cf5c1ad752eb8b8427) 及父版本（[MIT](https://github.com/yargs/yargs/blob/34d833aab18553aedee4b6cf5c1ad752eb8b8427/LICENSE)）。将 `ARCH4DOCS_HISTORY` 指向含 `yargs` 的本地目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k yargs_list_expansion`。该测试仅从 Git 读取 README 和 API 手册，核对局部修订、上游手册和补充入口说明三种状态，不执行上游代码或随包分发手册。

[脚本接口定位复测](docs/arch4docs.md#脚本接口定位复测)沿用下列 Yargs（MIT）历史。将 `ARCH4DOCS_HISTORY` 指向包含 `yargs` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k yargs_methods`。测试从 [4ae5f57](https://github.com/yargs/yargs/commit/4ae5f5742e2ce7bd9d7b18f3de25c90a938e5cc3)、[0dd8fe4](https://github.com/yargs/yargs/commit/0dd8fe42ce98401fa54fd2458bf248bb38cb064d)、[34d833a](https://github.com/yargs/yargs/commit/34d833aab18553aedee4b6cf5c1ad752eb8b8427)、[8021675](https://github.com/yargs/yargs/commit/8021675da05763e13d9744aef953be65c0fd878f)、[3b86513](https://github.com/yargs/yargs/commit/3b865131b31e4bb9959c5bd34dc0a0a0dcf51630)、[1341519](https://github.com/yargs/yargs/commit/1341519c0a3755072325e1b70f8fbaedd54c4d5b) 及父版本读取关联脚本、测试和单页手册，验证默认清单。测试包不含上游文件。

[第十三批首次修订评测](docs/arch4docs.md#第十三批首次修订评测) 使用 5 Monkeys Agency AB 的 [RESPX 57d8c29](https://github.com/lundberg/respx/tree/57d8c29705fdbbaeb5cd216f1ea3bb0386d7ba16)（[BSD-3-Clause](https://github.com/lundberg/respx/blob/57d8c29705fdbbaeb5cd216f1ea3bb0386d7ba16/LICENSE.md)）及 James Halliday 和贡献者的 [Yargs 3f99b82](https://github.com/yargs/yargs/tree/3f99b828f79b0e3a75acc9be0ce9eac571e6e363)（[MIT](https://github.com/yargs/yargs/blob/3f99b828f79b0e3a75acc9be0ce9eac571e6e363/LICENSE)）。仅在临时副本分析历史差异，未执行或分发上游代码和手册。

依赖范围复测使用 RESPX [179deb9](https://github.com/lundberg/respx/commit/179deb9b6e83061b6741ef74e1586664440fbaa6) 及父版本。将 `ARCH4DOCS_HISTORY` 指向包含 `respx` 仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k respx_setup_requirement`。测试读取本地 Git 的 `setup.py`、`README.md` 和 `docs/index.md`，检查只更新最低版本后是否还会提示缺失的上限。

[钩子例外复核](docs/arch4docs.md#钩子例外复测) 使用 Sindre Sorhus 的 Got [d6fb3bd](https://github.com/sindresorhus/got/commit/d6fb3bda78137b03a57d4ab85be144b9f54f9944) 及父版本（[MIT](https://github.com/sindresorhus/got/blob/d6fb3bda78137b03a57d4ab85be144b9f54f9944/license)）。将 `ARCH4DOCS_HISTORY` 指向含 `got` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k got_hook_exception`。测试只从本地 Git 读取异常声明、Promise 测试文件及异常和钩子两页手册，不执行或分发上游代码与文档。

[第十二批首次修订评测](docs/arch4docs.md#第十二批首次修订评测) 取自 Sindre Sorhus 的 [Conf 4b48955](https://github.com/sindresorhus/conf/tree/4b4895551419a7aa162048b45a70cc605cc789df)（[MIT](https://github.com/sindresorhus/conf/blob/4b4895551419a7aa162048b45a70cc605cc789df/license)）和 Matteo Collina、David Mark Clements 及其他贡献者的 [Pino 180d249](https://github.com/pinojs/pino/tree/180d2494d079d110586f097132a76dbc86764874)（[MIT](https://github.com/pinojs/pino/blob/180d2494d079d110586f097132a76dbc86764874/LICENSE)）。在本地临时副本中比较父版本、生产变更和独立首稿。未执行上游代码，也未将上游源码、手册或附件打包进测试。采样和评分方法见评测记录。

字段注释复测沿用上述两个 MIT 仓库的本地 Git 历史。将 `ARCH4DOCS_HISTORY` 指向包含 `conf`、`pino` 的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k field_comments`。测试只从 Conf [3e04d61](https://github.com/sindresorhus/conf/commit/3e04d617c569b5aa860a25bcdde85f203d7a5811)、[d22f423](https://github.com/sindresorhus/conf/commit/d22f423dbd685ba4fdd360827e75bda8a51039cb)、[83e2671](https://github.com/sindresorhus/conf/commit/83e267178fb6d19e6447eb3ac3ed0ce5ea1258a0)、Pino [cefb92a](https://github.com/pinojs/pino/commit/cefb92aa955911399f95c20f6d6b6b4960141a92) 及各自父版本读取类型声明和对应手册页。整仓覆盖与读取成本见[第十二批复测](docs/arch4docs.md#第十二批首次修订评测)。

跨页复核沿用 Pino `cefb92a` 及父版本（[MIT](https://github.com/pinojs/pino/blob/cefb92aa955911399f95c20f6d6b6b4960141a92/LICENSE)）。运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k field_context`，依次比较仅更新类型声明、补改 API 手册、再更新 `SECURITY.md` 时的定位结果。测试从本地 Git 读取这三个文件。

公开成员清单复测使用 Pino [feef9ac](https://github.com/pinojs/pino/commit/feef9ac768756c9fa5f512e23a78143affa8fa8c)、[ebe4ac2](https://github.com/pinojs/pino/commit/ebe4ac2fef804c02f1d6e69bc0494fcdecd7cebf) 和 Sindre Sorhus 的 p-retry [6a89827](https://github.com/sindresorhus/p-retry/commit/6a898279685699ed3934a402c84d7d5e44ccff4e) 及各自父版本。将 `ARCH4DOCS_HISTORY` 指向含 `pino` 和 `p-retry` 的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k member_list`。测试读取本地声明和手册，核对修改前后的提示。另筛查本节已标注 MIT 许可的 Pino `180d249`、p-retry `ac3c4cd`、p-map `0efc93a`、p-throttle `a0d20bf`、Fastify `cacaf30e` 和 Execa `6f856d5`，见[六仓筛查范围与限制](docs/arch4docs.md#公开成员清单复测)。

[成员条件复核](cleararch/core/member_lists.py)使用 Pino [ebe4ac2](https://github.com/pinojs/pino/commit/ebe4ac2fef804c02f1d6e69bc0494fcdecd7cebf) 及其父版本作为测试样本（[MIT](https://github.com/pinojs/pino/blob/ebe4ac2fef804c02f1d6e69bc0494fcdecd7cebf/LICENSE)）。将 `ARCH4DOCS_HISTORY` 指向包含 `pino` 本地 Git 仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k member_list_pino_browser`。测试从本地读取 `pino.d.ts`、`browser.js` 和 `docs/browser.md`，比较缺少条目、只说明部分条件和上游修订三个状态。测试包不附带这些文件，也不执行上游脚本。[识别范围和成本](docs/arch4docs.md#成员适用条件复测)

[第十一批首次修订评测](docs/arch4docs.md#第十一批首次修订评测) 使用 Sindre Sorhus 的 [p-throttle a0d20bf](https://github.com/sindresorhus/p-throttle/tree/a0d20bf8c1a5f0067b1dce529b1ff013878591d3)（[MIT](https://github.com/sindresorhus/p-throttle/blob/a0d20bf8c1a5f0067b1dce529b1ff013878591d3/license)）和 Encode OSS Ltd 的 [Django REST framework bf3505d](https://github.com/encode/django-rest-framework/tree/bf3505db9ee4c4233f5054692ba39d922f659c1f)（[BSD-3-Clause](https://github.com/encode/django-rest-framework/blob/bf3505db9ee4c4233f5054692ba39d922f659c1f/LICENSE.md)）的 Git 历史。仅在本地隔离副本中读取和比较，不运行或分发上游程序、手册或附件。将 `ARCH4DOCS_HISTORY` 指向含 `django-rest-framework` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k framework_runtime` 可复测 [b9687ce](https://github.com/encode/django-rest-framework/commit/b9687ce8f09b4ff599d49480d6ad5c120a6ffd50) 的版本清单定位。

同一 Django REST framework 仓库的 [657e4af](https://github.com/encode/django-rest-framework/commit/657e4afe1083eff831f62c9f6454cfaeccc9255d) 用于复核条件模板与手册表格的对应关系（Encode OSS Ltd，[BSD-3-Clause](https://github.com/encode/django-rest-framework/blob/657e4afe1083eff831f62c9f6454cfaeccc9255d/LICENSE.md)）。沿用上述环境变量，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k framework_template`。测试从本地 Git 读取渲染器和手册的前后版本，只断言定位和提示变化。整仓结果见[第十一批复测](docs/arch4docs.md#第十一批首次修订评测)。

资源声明复核采用 Encode OSS Ltd 的 [Django REST framework a17a447](https://github.com/encode/django-rest-framework/commit/a17a4472e193845bfcab5114b8f8e81a503e4eaa) 及父版本（[仓库 BSD-3-Clause](https://github.com/encode/django-rest-framework/blob/a17a4472e193845bfcab5114b8f8e81a503e4eaa/LICENSE.md)）。第三方资源另见该版本的 [Bootstrap](https://github.com/encode/django-rest-framework/blob/a17a4472e193845bfcab5114b8f8e81a503e4eaa/licenses/bootstrap.md) 和 [图标声明](https://github.com/encode/django-rest-framework/blob/a17a4472e193845bfcab5114b8f8e81a503e4eaa/licenses/bootstrap-icons.md)。沿用上述环境变量，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k framework_asset_notices` 可复测样式表和七个图标。另用下文列明版本及仓库许可的 Typer `3b240b5ab` 和 Fastify `cacaf30e` 的 SVG 做独立对照。仅本地读取，不随测试分发素材。

外链范围复测使用同一 DRF `a17a447` 的手册页和父版本。运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k framework_link_scope` 可比较总览误链与正常的锚点迁移。另在上述 Typer 和 Fastify 版本的本地历史中回放六次手册外链修改，具体提交见[第十一批复测](docs/arch4docs.md#第十一批首次修订评测)。仅比较仓库内的引用，未请求目标网站。

[源码旧文与示例复核](docs/arch4docs.md#源码旧文与示例复核) 使用 Sindre Sorhus 的 Got [33b3ab4](https://github.com/sindresorhus/got/commit/33b3ab44577d9a80be957ae1bb8b1c5b98ae8f31)（[MIT](https://github.com/sindresorhus/got/blob/33b3ab44577d9a80be957ae1bb8b1c5b98ae8f31/license)）、Ky [13c8da5](https://github.com/sindresorhus/ky/commit/13c8da559c940c4abd9c741a56ea4603c25a0383) 和 [7f0137d](https://github.com/sindresorhus/ky/commit/7f0137dc42bbebc8652649a8139065c0dd4dff0b)（[MIT](https://github.com/sindresorhus/ky/blob/13c8da559c940c4abd9c741a56ea4603c25a0383/license)）、Execa [e8bab97](https://github.com/sindresorhus/execa/commit/e8bab97df3e054eff65ecf28d161d3952c6b25e3) 和 [698a1b8](https://github.com/sindresorhus/execa/commit/698a1b845eefa38cd7b390a96a00756d856c779f)（[MIT](https://github.com/sindresorhus/execa/blob/e8bab97df3e054eff65ecf28d161d3952c6b25e3/license)）及各自父版本。将 `ARCH4DOCS_HISTORY` 指向含 `got`、`ky`、`execa` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k source_copy` 可复测每仓第一例的指定文件。仅从本地 Git 读取差异和手册，不执行或分发上游实现、示例或文档。五仓筛查的起点和许可见下文。

[输入采用条件复核](docs/arch4docs.md#输入采用条件复核) 使用 Frost Ming 的 PDM [6a4fc0d](https://github.com/pdm-project/pdm/commit/6a4fc0d47233d659a324cd1135c7d58288ed9fd8)、[da5977b](https://github.com/pdm-project/pdm/commit/da5977b94c3145816d60b9fa674af3bf38ec7140)、[512b6a5](https://github.com/pdm-project/pdm/commit/512b6a570260310dd960db8afaaa2300d5852272) 及各自父版本（[MIT](https://github.com/pdm-project/pdm/blob/da5977b94c3145816d60b9fa674af3bf38ec7140/LICENSE)）。将 `ARCH4DOCS_HISTORY` 指向含 `pdm` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k input_condition` 可复测 `da5977b` 的读取条件、测试断言、手册定位和修订后的提示消退。跨仓筛查所用的 11 个版本与许可均列于下文。只读取本地 Git 内容，不执行上游代码，不分发其源码、测试或手册。

为估计带例外的范围判断出现的频率，还筛查了下文已列出版本和许可的 Fastify `cacaf30e`、Got `416781963`、Execa `6f856d5` 和 Ky `1feef4d` 的 JavaScript、TypeScript 变更。筛查范围和结果见[带例外的范围复核](docs/arch4docs.md#带例外的范围复核)。

[带例外的范围复核](docs/arch4docs.md#带例外的范围复核) 使用 The Fastify team 的 [Fastify 378a3a8a](https://github.com/fastify/fastify/commit/378a3a8af98e4e21cc8e7e33de3c7bffcef17e3e) 及其父版本（[MIT](https://github.com/fastify/fastify/blob/378a3a8af98e4e21cc8e7e33de3c7bffcef17e3e/LICENSE)）。将 `ARCH4DOCS_HISTORY` 指向包含 `fastify` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k guard_range`。测试从本地 Git 读取判断逻辑和序列化手册，分别核对更新前后的复核提示。仓库只保存测试步骤和预期结果，不包含上游源码或手册副本。

[错误目录复核](docs/arch4docs.md#错误目录复核) 使用 Fastify [82328145](https://github.com/fastify/fastify/commit/823281459d16e34e69bea3c72d013348b0a3c979)、[378a3a8a](https://github.com/fastify/fastify/commit/378a3a8af98e4e21cc8e7e33de3c7bffcef17e3e) 和 [41d413b3](https://github.com/fastify/fastify/commit/41d413b31366ba4c14c2362694ddc245f4aab615)（[MIT](https://github.com/fastify/fastify/blob/41d413b31366ba4c14c2362694ddc245f4aab615/LICENSE)）、Got [d6fb3bd](https://github.com/sindresorhus/got/commit/d6fb3bda78137b03a57d4ab85be144b9f54f9944) 和 [6a6d2a9](https://github.com/sindresorhus/got/commit/6a6d2a93d9557c94ef3bd013c16462f97faca6a4)（[MIT](https://github.com/sindresorhus/got/blob/6a6d2a93d9557c94ef3bd013c16462f97faca6a4/license)）及 Ky [e75f7fc](https://github.com/sindresorhus/ky/commit/e75f7fc0e82e5c0687ae32f537bbe54fcb8c3a44)（[MIT](https://github.com/sindresorhus/ky/blob/e75f7fc0e82e5c0687ae32f537bbe54fcb8c3a44/license)）与各自父版本。将 `ARCH4DOCS_HISTORY` 指向含 `fastify`、`got` 和 `ky` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k error_catalog` 可复测其中四例。测试只读本地 Git 中的声明、使用处与手册，不执行或分发上游内容。

[默认值复核](docs/arch4docs.md#默认值复核) 使用 Fastify [b7b06cf4](https://github.com/fastify/fastify/commit/b7b06cf4ff8d1c0d150078640053c7329edfb521)（[MIT](https://github.com/fastify/fastify/blob/b7b06cf4ff8d1c0d150078640053c7329edfb521/LICENSE)）和 Poetry [45a58f0](https://github.com/python-poetry/poetry/commit/45a58f0f01d697f271d2271a37783e5862ca6460)（[MIT](https://github.com/python-poetry/poetry/blob/45a58f0f01d697f271d2271a37783e5862ca6460/LICENSE)）及其父版本。将 `ARCH4DOCS_HISTORY` 指向包含 `fastify` 和 `poetry` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k default_change`。测试仅从本地 Git 读取测试标题、配置读取逻辑和手册，不执行或分发上游内容。

[第十批首次修订评测](docs/arch4docs.md#第十批首次修订评测) 使用 [Fastify cacaf30e](https://github.com/fastify/fastify/tree/cacaf30e2d2b7e476baa06760ccf9aea4cd1d49a)（[MIT](https://github.com/fastify/fastify/blob/cacaf30e2d2b7e476baa06760ccf9aea4cd1d49a/LICENSE)）和 [PDM 93840c9](https://github.com/pdm-project/pdm/tree/93840c9092ea33e161da9632577ede14e486da0c)（[MIT](https://github.com/pdm-project/pdm/blob/93840c9092ea33e161da9632577ede14e486da0c/LICENSE)）各自的 Git 历史。每仓取五次生产代码与手册同改和一次无 Markdown 改动的对照。仅在本地临时副本中读取、试改和比较，不执行上游程序，不分发源码、手册或补丁。

[组合条件复核](docs/arch4docs.md#组合条件复核) 使用 Got [416781963](https://github.com/sindresorhus/got/commit/4167819633e1f340d1279e35a9996676dcbbc35f) 及其父版本（[MIT](https://github.com/sindresorhus/got/blob/4167819633e1f340d1279e35a9996676dcbbc35f/license)）。将 `ARCH4DOCS_HISTORY` 指向含 `got` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k grouped_condition`。测试从本地 Git 读取选项声明和重试手册，不执行或分发上游文件。句式筛查还复用下列 MIT 语料的历史，包括 Ky `1feef4d`、Execa `6f856d5`、p-queue `7f272ab` 和 p-retry `ac3c4cd`。

[新增教程复核](docs/arch4docs.md#新增教程复核) 使用 Typer [3b240b5ab](https://github.com/fastapi/typer/commit/3b240b5ab8e493e2b2b1af222ac37a4b09d10fb0) 及其父版本（[MIT](https://github.com/fastapi/typer/blob/3b240b5ab8e493e2b2b1af222ac37a4b09d10fb0/LICENSE)）。将 `ARCH4DOCS_HISTORY` 指向包含 `typer` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k tutorial_page`。测试从本地 Git 读取导航、两篇相邻教程、新教程及对应示例，核对补页前后的提示。仓库不附带上游原件，测试不运行示例或站点插件。

[调用形式与参数迁移](docs/arch4docs.md#调用形式与参数迁移) 复用 Got [d6fb3bda7](https://github.com/sindresorhus/got/commit/d6fb3bda78137b03a57d4ab85be144b9f54f9944)（[MIT](https://github.com/sindresorhus/got/blob/d6fb3bda78137b03a57d4ab85be144b9f54f9944/license)）与 Typer [9038e2637](https://github.com/fastapi/typer/commit/9038e26370daf38cb29ac4ec4ccc6acc469390af)（[MIT](https://github.com/fastapi/typer/blob/9038e26370daf38cb29ac4ec4ccc6acc469390af/LICENSE)）及其父版本。将 `ARCH4DOCS_HISTORY` 指向含 `got` 和 `typer` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k call_form`。只在本地比较声明与手册，不执行或分发上游文件。

[普通匹配的跨页排序](docs/arch4docs.md#普通匹配的跨页排序) 复用下列第八、九批固定版本的 Execa、Poetry、Got 和 Typer 历史。对比默认清单前十项的目标页覆盖、其他文件数量和行号命中，并用 `python -m unittest tests.test_arch4docs_changes.OrdinaryMaintenance -k page_matches` 验证分页与摘要。

[测试条件对照](docs/arch4docs.md#测试条件对照) 使用 Got [99a3e1264](https://github.com/sindresorhus/got/commit/99a3e12647ea49bdfea5d066143258096c12166b)、[d6fb3bda7](https://github.com/sindresorhus/got/commit/d6fb3bda78137b03a57d4ab85be144b9f54f9944)（[MIT](https://github.com/sindresorhus/got/blob/d6fb3bda78137b03a57d4ab85be144b9f54f9944/license)）和 Ky [6b675693](https://github.com/sindresorhus/ky/commit/6b6756935c2d62897c89eaeb79cc30bc8cf1f5da)（[MIT](https://github.com/sindresorhus/ky/blob/6b6756935c2d62897c89eaeb79cc30bc8cf1f5da/license)）与各自父版本。将 `ARCH4DOCS_HISTORY` 指向含 `got` 和 `ky` 克隆的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges -k condition_pair`。适用范围抽查复用本节已有的八个 MIT 仓库版本，各取 100 次非合并提交。仅从本地历史提取位置并比较，不执行或分发上游程序、测试和手册。

[弃用与跨页迁移复测](docs/arch4docs.md#弃用与跨页迁移复测) 使用 Got [99a3e1264](https://github.com/sindresorhus/got/commit/99a3e12647ea49bdfea5d066143258096c12166b) 和父版本的选项声明、分页说明、迁移指南、使用技巧与 README（[MIT](https://github.com/sindresorhus/got/blob/99a3e12647ea49bdfea5d066143258096c12166b/license)）。测试从本地 Git 读取，不执行或分发上游程序与手册。将 `ARCH4DOCS_HISTORY` 指向包含 `got` 仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_got_deprecated_member_locates_migration_pages_and_readme`。

[发布记录复测](docs/arch4docs.md#发布记录复测) 使用 Typer [6619856e6](https://github.com/fastapi/typer/commit/6619856e659eca3b44d241e2e14ac86c6c0dc1db) 和 [df43d4621](https://github.com/fastapi/typer/commit/df43d462110b7ae60c85fa1f9012e3ff14b498a2) 及各自父版本的版本声明和发布记录（[MIT](https://github.com/fastapi/typer/blob/df43d462110b7ae60c85fa1f9012e3ff14b498a2/LICENSE)）。测试仅从本地 Git 读取这两个文件，不执行上游程序，仓库不附带原件。将 `ARCH4DOCS_HISTORY` 指向包含 `typer` 仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_typer_release_notes_keep_the_pending_heading`。

[内嵌示例与高亮复测](docs/arch4docs.md#内嵌示例与高亮复测) 使用 Typer [897c47011](https://github.com/fastapi/typer/commit/897c470114d1e2d599994d732d66267489b3db30) 和 [9038e2637](https://github.com/fastapi/typer/commit/9038e26370daf38cb29ac4ec4ccc6acc469390af) 与各自父版本的数值、帮助教程及示例（[MIT](https://github.com/fastapi/typer/blob/9038e26370daf38cb29ac4ec4ccc6acc469390af/LICENSE)）。仅从本地 Git 读取并解析，不执行或分发上游代码及手册。将 `ARCH4DOCS_HISTORY` 指向包含 `typer` 仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_typer_include_highlights_and_numbered_siblings`。

[第九批首次修订评测](docs/arch4docs.md#第九批首次修订评测) 使用 [Got 416781963](https://github.com/sindresorhus/got/tree/4167819633e1f340d1279e35a9996676dcbbc35f)（[MIT](https://github.com/sindresorhus/got/blob/4167819633e1f340d1279e35a9996676dcbbc35f/license)）和 [Typer a58230023](https://github.com/fastapi/typer/tree/a5823002313021dc32e2848a6e69e5703dbd82da)（[MIT](https://github.com/fastapi/typer/blob/a5823002313021dc32e2848a6e69e5703dbd82da/LICENSE)）各自的 Git 历史。每仓选取五次生产代码与公开文档同改的提交和一次无 Markdown 改动的对照，核对跨页说明、示例与发布记录。仅在本地临时副本解析和比较，不运行或分发上游程序及资料。

[模式与输出类型复测](docs/arch4docs.md#模式与输出类型复测) 使用 Execa [5ea2900](https://github.com/sindresorhus/execa/commit/5ea2900f0dc5cf547da41c428652312632876744) 与父版本的流适配器、API、流和转换手册（[MIT](https://github.com/sindresorhus/execa/blob/5ea2900f0dc5cf547da41c428652312632876744/license)）。测试只从本地 Git 读取文件，不执行或分发上游程序及手册。将 `ARCH4DOCS_HISTORY` 指向包含 `execa` 仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_execa_mode_output_retains_string_case_until_duplex_is_covered`。

[Git 依赖示例复测](docs/arch4docs.md#git-依赖示例复测) 使用 Poetry [0b48e9b](https://github.com/python-poetry/poetry/commit/0b48e9ba0fab28ef34a91f555b81d3b7d6674de0) 与父版本的 Git 解析器和依赖手册（[MIT](https://github.com/python-poetry/poetry/blob/0b48e9ba0fab28ef34a91f555b81d3b7d6674de0/LICENSE)）。测试只从本地 Git 读取文件，逐项核对两种写法，不执行上游代码、不访问示例网址、不分发上游文件。将 `ARCH4DOCS_HISTORY` 指向包含 `poetry` 仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_poetry_git_revision_follows_both_dependency_forms`。

[跨页状态条件复测](docs/arch4docs.md#跨页状态条件复测) 使用 Execa [f6de9be](https://github.com/sindresorhus/execa/commit/f6de9be4d08389c7dfef167b46c08a72f023ad5d) 和父版本的类型声明与 Markdown 手册（[MIT](https://github.com/sindresorhus/execa/blob/f6de9be4d08389c7dfef167b46c08a72f023ad5d/license)）。测试从本地 Git 读取文件，依次核对声明、部分手册和完整手册的变化。仓库只保存版本号、读取步骤和预期位置，不分发上游文件或运行上游程序。将 `ARCH4DOCS_HISTORY` 指向包含 `execa` 仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_execa_property_state_survives_partial_manual_revision`。

[共享命令选项复测](docs/arch4docs.md#共享命令选项复测) 使用 Poetry [142d70d](https://github.com/python-poetry/poetry/commit/142d70d104cbec65db28619e5468496158f3584b) 和父版本的命令定义、继承关系及命令手册（[MIT](https://github.com/python-poetry/poetry/blob/142d70d104cbec65db28619e5468496158f3584b/LICENSE)）。另用同一仓库的 11 次历史变更检查短别名、子命令与无文档改动的情况。只读取本地 Git 对象，不执行或分发上游文件。将 `ARCH4DOCS_HISTORY` 指向包含 `poetry` 仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_poetry_command_option_follows_filtered_sync_options`。

[第八批首次修订评测](docs/arch4docs.md#第八批首次修订评测) 使用 [Execa 6f856d5](https://github.com/sindresorhus/execa/tree/6f856d55bd3ea8b3f240a7fc4502d2ac50697eec)（[MIT](https://github.com/sindresorhus/execa/blob/6f856d55bd3ea8b3f240a7fc4502d2ac50697eec/license)）与 [Poetry c313827](https://github.com/python-poetry/poetry/tree/c3138275d576db729d5d7f96726d1bab891450ab)（[MIT](https://github.com/python-poetry/poetry/blob/c3138275d576db729d5d7f96726d1bab891450ab/LICENSE)）的本地 Git 历史。各取五次代码和公开手册同改、一次仅需检查代码的对照，验证跨页行为条件和命令选项的覆盖。只在临时副本中读取与比对，不执行上游程序或分发上游文件。

[独立发行说明片段复测](docs/arch4docs.md#独立发行说明片段复测) 使用 pipx [8107f75](https://github.com/pypa/pipx/commit/8107f7531cb01a41ed78090df7d0ef7d4320084d) 及父版本（[MIT](https://github.com/pypa/pipx/blob/8107f7531cb01a41ed78090df7d0ef7d4320084d/LICENSE)）。测试从本地 Git 读取配置、贡献指南、源码、测试及片段，核对安装和升级两种操作的测试位置。只解析文件，不运行或分发上游程序及资料。将 `ARCH4DOCS_HISTORY` 指向包含 `pipx` 的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_pipx_release_fragments_locate_both_commands_and_contributor_guide`。

[新函数的返回值与例外条件](docs/arch4docs.md#新函数的返回值与例外条件) 用 p-map [a05fd50](https://github.com/sindresorhus/p-map/commit/a05fd50f318e68712769a8042fa26fda1e300a92) 和父版本（[MIT](https://github.com/sindresorhus/p-map/blob/a05fd50f318e68712769a8042fa26fda1e300a92/license)）验证新增函数、仅补部分说明和完整修订。测试只从本地 Git 读取声明和手册，不执行或分发上游文件。将 `ARCH4DOCS_HISTORY` 指向包含 `p-map` 的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_p_map_export_contract_keeps_result_and_stop_rules_visible`。

[声明列表与导出函数复测](docs/arch4docs.md#声明列表与导出函数复测) 选用 p-map 的三个提交及其父版本，分别核对同一属性的多处变更 [cada71d](https://github.com/sindresorhus/p-map/commit/cada71d3fd121d84be7d1d387e476dd50d82ff39)、并发策略列表 [d9cd930](https://github.com/sindresorhus/p-map/commit/d9cd930fe93c2b2d39314fe7b73cf3a89460b51c) 和迭代器释放说明 [1051ec7](https://github.com/sindresorhus/p-map/commit/1051ec70aa1b0f5e7cafe15c85311729386370c6)。三版均采用 [MIT 许可](https://github.com/sindresorhus/p-map/blob/1051ec70aa1b0f5e7cafe15c85311729386370c6/license)。测试只从本地 Git 读取 `index.d.ts` 和 `readme.md`，不执行上游代码，也不随项目分发这两个文件。将 `ARCH4DOCS_HISTORY` 指向包含 `p-map` 仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_p_map_property_prose_tracks_lists_functions_and_multiple_edits`。

[待发布区定位复测](docs/arch4docs.md#待发布区定位复测) 使用 Hatch [6744e60](https://github.com/pypa/hatch/commit/6744e6038c9f026cde718666f12501545c13556d) 和父版本的命令入口、子命令与两份发布历史（[MIT](https://github.com/pypa/hatch/blob/6744e6038c9f026cde718666f12501545c13556d/LICENSE.txt)）。从本地 Git 读取，不执行或分发上游程序。将 `ARCH4DOCS_HISTORY` 指向包含 `hatch` 仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_hatch_release_notes_follow_imported_test_command`。

[配置规则与过滤范围复测](docs/arch4docs.md#配置规则与过滤范围复测) 使用 Pydantic Settings [b72048e](https://github.com/pydantic/pydantic-settings/commit/b72048ec1e4c10e74ab55d551febd3696d95ebe8) 及父版本（[MIT](https://github.com/pydantic/pydantic-settings/blob/b72048ec1e4c10e74ab55d551febd3696d95ebe8/LICENSE)）。测试从本地 Git 读取输入，检查旧手册、部分修订和上游修订中的过滤范围提示，不执行或分发上游代码。将 `ARCH4DOCS_HISTORY` 指向包含 `pydantic-settings` 的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_settings_policy_scope_joins_unknown_inputs_with_prefix_exceptions`。

[类型声明与手册复测](docs/arch4docs.md#类型声明与手册复测) 用 [p-retry ece57b2](https://github.com/sindresorhus/p-retry/commit/ece57b2920f5185d60e755fa516133411af1c938)（[MIT](https://github.com/sindresorhus/p-retry/blob/ece57b2920f5185d60e755fa516133411af1c938/license)）核对改写和新增的条件，用 [globby b807852](https://github.com/sindresorhus/globby/commit/b8078522e0d5895b9cb7be74253161d9d5bc1cb3)、[19e1fce](https://github.com/sindresorhus/globby/commit/19e1fce28f0fd2cf95b973d772009ba9a74786c6) 和 [51555b2](https://github.com/sindresorhus/globby/commit/51555b26d780002f2fe7b2aaddc45f36d8ad339d)（[MIT](https://github.com/sindresorhus/globby/blob/b8078522e0d5895b9cb7be74253161d9d5bc1cb3/license)）核对带链接的措辞和同名属性。上游文件只作为本地输入，不执行或分发。将 `ARCH4DOCS_HISTORY` 指向包含 `p-retry` 的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_retry_property_prose_finds_changed_and_inserted_conditions` 可复现六处定位。

[Pydantic Settings 计数范围复测](docs/arch4docs.md#pydantic-settings-计数范围复测) 只从本地 Git 读取 [fead37e](https://github.com/pydantic/pydantic-settings/commit/fead37e6dadb22b3e48d6f8c7de6f1b079e41211) 及父版本的源码与手册（[MIT](https://github.com/pydantic/pydantic-settings/blob/fead37e6dadb22b3e48d6f8c7de6f1b079e41211/LICENSE)）。测试验证能否从公开手册发现计数范围不明确的段落，不执行或分发上游程序。将 `ARCH4DOCS_HISTORY` 指向包含 `pydantic-settings` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_pydantic_count_scope_follows_a_public_manual_reference`。

[语料测试和历史回放](tests/test_arch4docs_corpus.py) 从本地 Git 仓库读取指定版本。下表列出语料快照或历史选样起点，自动化回放提交见测试文件。p-queue 和 Starlette 用于[跨仓维护评测](docs/arch4docs.md#跨仓维护评测)，分别检验事件与类型说明、请求手册与历史归档。完整文档和附件不随 ClearArch 分发。

资源保全测试在 [MkDocs 694a602](https://github.com/mkdocs/mkdocs/tree/694a6028f649de6881ddc13496077856dcb3abc6)、HTTPX 和 Commander.js 的临时副本中移除链接，核对能否定位并恢复原引用。另用 [HTTPX be56b74](https://github.com/encode/httpx/commit/be56b747350008b7b0456242691919f9086c0f32) 检验修改文档锚点是否误报。

[MkDocs 目录仓库更名](https://github.com/mkdocs/mkdocs/commit/3363c615de2efe61f067d4ce3517da00a27ac8a6) 和 [Commander.js 选项示例变更](https://github.com/tj/commander.js/commit/d6609677a5ff6f256298fe6e06c888fbe997edb2) 用于检查只改源码时，能否定位旧网址、引用定义和多份手册共用的示例。

MkDocs 的 [预览命令选项](https://github.com/mkdocs/mkdocs/commit/930ae26a55436f7e1706d6076befb2853c8a0285) 用于验证新选项能否触发旧限制复核。[插件配置](https://github.com/mkdocs/mkdocs/commit/7ab01c24ffb64baf89f66e6a9c33679678a5484c) 用于检验源码路径被跳过时，原始任务描述能否定位已有配置示例。

HTTPX 的 [SOCKS5 支持](https://github.com/encode/httpx/commit/8dc9b6bd59114439128d23a60609bee09daf508c) 用于验证新增可选安装组后，能否同时定位依赖列表和仍然声称不支持该功能的段落。

HTTPX 的 [迭代器签名修正](https://github.com/encode/httpx/commit/deb904dd156157a596290b9a94e91943d6cf316e) 用于检验普通需求能否同时定位同步和异步方法，并将修订后的整页与上游版本逐字节比较。

Commander.js 的 [兼容属性](https://github.com/tj/commander.js/commit/7d234372fb7d23b948a756c572d3350fef19191c)、[方法弃用](https://github.com/tj/commander.js/commit/580286c9f21f72d4b6ff7f3f01fbfb057e94dbe3) 和 [撤回弃用](https://github.com/tj/commander.js/commit/2e76741f46de787518b2ce321d0ab4d02d1501e3) 用于区分源码中的别名、版本标记及标记移除，检查中英文指南和示例位置。

Commander.js 的 [选项存储方式变更](https://github.com/tj/commander.js/commit/832e62a40e1ee466cb1e2fd083d78e6a1a43cda7) 和 [通配命令变更](https://github.com/tj/commander.js/commit/a546970f42082d6ecc617a757bce46bcfe78b25f) 用于检验跨语言手册定位。测试读取两次变更前的文档，用共享示例查找可能需要复核的另一份指南。上游修改范围仅供对照，不能据此认定各语言版本必须同步。

[p-queue 的事件条件变更](https://github.com/sindresorhus/p-queue/commit/aeedf53ccdbff336dfbacdea13cee24516f87978) 用于复测同一调用影响多种事件时的默认定位。将 `ARCH4DOCS_HISTORY` 指向包含 `p-queue` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_event_guard_covers_every_changed_event`。同一测试类的 `test_queue_return_contract_points_to_general_result` 使用[返回契约变更](https://github.com/sindresorhus/p-queue/commit/36e83aa7c58deed3be055001e4786eed5bc17281)，验证通用返回说明与源码注释的对应位置。两项复测均不计入新样本成绩。

[Starlette 的发布记录迁移](https://github.com/encode/starlette/commit/c150aac30f5933b51147745f7810363676076db8) 用于检查站点入口转向外部服务后，能否找到仍留在本地的历史页面。将 `ARCH4DOCS_HISTORY` 指向包含 `starlette` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_starlette_external_navigation_preserves_archived_links`。测试在临时副本中迁移页面，核对正文、相对链接与锚点。

[globby 和 Python-Markdown 的独立评测](docs/arch4docs.md#globby-和-python-markdown-的独立评测) 从文件匹配和 Markdown 解析两个领域抽取变更，核对多处选项约束、语法边界和手册链接。评测仅读取本地仓库文件，不执行上游代码。

[globby 多接口变更](https://github.com/sindresorhus/globby/commit/b8078522e0d5895b9cb7be74253161d9d5bc1cb3) 用于核对同组选项在任务生成和忽略规则查询中的适用范围。将 `ARCH4DOCS_HISTORY` 指向包含 `globby` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_globby_changed_function_options_cover_separate_calls`。该测试只读取类型声明和手册。

[globby 全局忽略规则变更](https://github.com/sindresorhus/globby/commit/51555b26d780002f2fe7b2aaddc45f36d8ad339d) 用于验证新增选项时能否找到另一节中的文件系统要求。将 `ARCH4DOCS_HISTORY` 指向包含 `globby` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_globby_new_option_checks_existing_adapter_requirement`。测试在临时副本中分别核对未修订、只补充状态查询和同步修订读取条件的结果。

[Python-Markdown 自动链接变更](https://github.com/Python-Markdown/markdown/commit/527b81ee8add2782e97db5c27e35ba46c1779b71) 用于检查测试文本和现行手册的排序。将 `ARCH4DOCS_HISTORY` 指向包含 `markdown` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_markdown_task_keeps_strong_test_match_beside_current_manuals`。测试使用该提交的标题查询，核对总览入口、测试位置、显式路径检索和修订后的正文位置。详见[自动链接复测](docs/arch4docs.md#python-markdown-自动链接复测)。

[Python-Markdown 拼写修订](https://github.com/Python-Markdown/markdown/commit/4177c1b8f38541b40111f0258919e000d1a76a50) 和父版本用于[核对旧引用与本次风险的排序](docs/arch4docs.md#混合修订的复核成本)。仅将本地 Git 中的文档和站点配置作为测试输入，遵循该版本的 [BSD-3-Clause](https://github.com/Python-Markdown/markdown/blob/4177c1b8f38541b40111f0258919e000d1a76a50/LICENSE.md)。将 `ARCH4DOCS_HISTORY` 指向包含 `markdown` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_markdown_typo_edits_keep_changed_api_labels_ahead_of_prior_gaps`。

[Python-Markdown 强调语法处理器变更](https://github.com/Python-Markdown/markdown/commit/6f825aa753d672ec2d8ec5bc7b70d14b919d2fe1) 用于核对现行 API 手册优先级和历史页分页。测试还检查旧类声明与手册引用的位置，并在更新引用后核对提示是否消失。站点插件的渲染结果不在测试范围内。将 `ARCH4DOCS_HISTORY` 指向包含 `markdown` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_markdown_release_pages_follow_current_api_evidence`。

[python-dotenv 工具迁移](https://github.com/theskumar/python-dotenv/commit/02b68577f37da2c4f4b9377d7a0ca2b58fdacf20) 用于核对测试和文档构建两组命令。将 `ARCH4DOCS_HISTORY` 指向包含 `python-dotenv` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_dotenv_runner_migration_reaches_test_and_documentation_commands`。测试只读 Git 文件，在临时副本中检查局部修订后的剩余提示。详见[工具迁移复测](docs/arch4docs.md#python-dotenv-工具迁移复测)。

[Ora 终端输出边界](https://github.com/sindresorhus/ora/commit/9dc32dcc82d7cbb60380f3428f07d67eb62e2129)（[MIT](https://github.com/sindresorhus/ora/blob/9dc32dcc82d7cbb60380f3428f07d67eb62e2129/license)）用于验证旧手册没有对应术语时，默认清单能否提示窗口缩放、未完成行和显示高度限制。将 `ARCH4DOCS_HISTORY` 指向含 `ora` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_ora_behavior_limits_without_matching_manual_text`。测试从 Git 读取源码与手册，核对位置，不执行上游程序。

[Ora 选项类型变更](https://github.com/sindresorhus/ora/commit/bc3a28363a9873304ffb56420cb55fe83a7f41e8) 用于核对只修改类型时仍与取值列表矛盾的情况。将 `ARCH4DOCS_HISTORY` 指向包含 `ora` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_ora_type_and_values_must_agree_after_partial_edit`。测试分两步应用上游手册中对应的行，核对提示出现和消失的位置。

使用同一父版本手册运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_ora_field_labels_keep_only_same_option_differences`，检验不同选项共用字段名时是否误报。测试核对保留下来的两对重复说明，再在临时目录加入一页独立编写的对照说明，验证同一选项在两个页面中的差异仍可定位。详见[字段比较复测](docs/arch4docs.md#参数字段比较复测)。

同一项 Ora 变更还用于核对导出接口与手册回调类型。沿用上面的语料目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_ora_callback_qualification_follows_changed_interface`。测试先只改声明文件，再应用上游手册修订，检查两种状态下的复核提示。

[Ky 和 Uvicorn 的独立评测](docs/arch4docs.md#ky-和-uvicorn-的独立评测) 使用回调、重试、协议和运行时选择等真实变更，核对维护范围、信息保全及无需修改文档时的误报。

[Uvicorn HTTP 自动选择变更](https://github.com/encode/uvicorn/commit/e1315645035c36af2a8d682ac9f8494aff57cfac) 的父版本用于构造局部改写丢失事件循环名称的场景。将 `ARCH4DOCS_HISTORY` 指向包含 `uvicorn` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_uvicorn_parallel_implementations_survive_http_update`。漏改来自评测中的候选修订。

[Uvicorn 连接年龄限制](https://github.com/encode/uvicorn/commit/f2f65902f0b8780bb9e404fb1998a47bc47c64c8) 用于验证新增命令行选项后，能否同时定位两份手册和 HTTP/1.1、HTTP/2 的边界测试。将 `ARCH4DOCS_HISTORY` 指向包含 `uvicorn` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_uvicorn_option_scope_points_to_both_protocols_and_manuals`。测试只读取该版本及其父版本的文件，不执行 Uvicorn 代码。

[Ky 的重试选项变更](https://github.com/sindresorhus/ky/commit/242c32728a4be7eacfa08bca1ae0b209444f83d1) 用于核对源码选项注释和手册提示框。将 `ARCH4DOCS_HISTORY` 指向包含 `ky` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_ky_retry_change_keeps_upload_note_visible_until_updated`。测试从指定版本读取内容，核对旧提示框的位置、修订后的状态和重试章节链接。

[Rust Book 跨章联动评测](docs/arch4docs.md#rust-book-跨章联动评测) 使用 [rust-lang/book 固定版本](https://github.com/rust-lang/book/tree/0dc9b6b273e51160f839868c1b8287a4e4221cec) 的历史正文，核对目录、术语、依赖版本与示例输出。上游[授权说明](https://github.com/rust-lang/book/blob/0dc9b6b273e51160f839868c1b8287a4e4221cec/COPYRIGHT)允许选用 MIT 或 Apache-2.0。评测只在临时目录读取 `src/` 文件，不执行上游程序，不随项目分发书稿。

复现 [安装命令与跨章说明联动](docs/arch4docs.md#rust-book-依赖版本复测) 时，将 `ARCH4DOCS_HISTORY` 指向包含 `book` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_book_install_pin_reaches_other_chapters`。测试从 [a46eff4](https://github.com/rust-lang/book/commit/a46eff49855fab6b8af6284925dbf1710fa0d7cb) 和父版本读取四篇文档，逐步核对旧版本、示例输出与接口提示。

复现 [标题术语联动](docs/arch4docs.md#rust-book-标题术语复测) 时，将 `ARCH4DOCS_HISTORY` 指向包含 `book` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_book_heading_term_reaches_index_and_both_chapters`。测试读取 [f78ab89](https://github.com/rust-lang/book/commit/f78ab89d7545ac17780e6a367055cc089f4cd2ec) 和父版本的四篇文档。

[第七批首次修订评测](docs/arch4docs.md#第七批首次修订评测) 使用 p-map 的单页 API 手册、Hatch 的多页手册和发布历史，并单列 pipx 的发行说明及文档整理任务。下表所示版本是 Git 历史抽样起点。只在本地临时副本读取上游文件，不执行上游程序，不分发上游文件。

[p-retry 和 Pydantic Settings 的首次修订评测](docs/arch4docs.md#p-retry-和-pydantic-settings-的首次修订评测) 核对重试时序、配置边界、参数序列化和无须改写手册的情况。使用以下仓库固定版本及其历史作为本地输入，不执行上游代码，不分发上游文件。

[p-limit 和 HTTP Core 的首次修订评测](docs/arch4docs.md#p-limit-和-http-core-的首次修订评测) 对照单页 API 说明、使用示例和多页手册的同步范围。使用下列 Git 版本的历史文件在临时目录评测，不执行上游代码，不分发上游文档。

[HTTP Core 公开入口复测](docs/arch4docs.md#http-core-公开入口复测) 使用 [13e281d](https://github.com/encode/httpcore/commit/13e281d1ae91bb9a1e41158702100e0daae545fe) 和父版本的历史文件（[BSD-3-Clause](https://github.com/encode/httpcore/blob/13e281d1ae91bb9a1e41158702100e0daae545fe/LICENSE.md)），验证基类参数变化能否定位跨页示例和目录。测试仅从本地 Git 读取输入，继承关系和手册定位由 ClearArch 独立分析。将 `ARCH4DOCS_HISTORY` 指向包含 `httpcore` 仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_httpcore_pool_option_reaches_async_examples_and_api_index`。

[HTTP Core 构造参数复测](docs/arch4docs.md#http-core-构造参数复测) 使用 [80d21ee](https://github.com/encode/httpcore/commit/80d21eefe5bcd7f5e8ee333e7ec043dec5e168bd) 和父版本的源码与手册作为测试输入（[BSD-3-Clause](https://github.com/encode/httpcore/blob/80d21eefe5bcd7f5e8ee333e7ec043dec5e168bd/LICENSE.md)）。Arch4Docs 独立实现参数转发和示例调用的静态比较。将 `ARCH4DOCS_HISTORY` 指向包含 `httpcore` 本地仓库的目录，运行 `python -m unittest tests.test_arch4docs_corpus.HistoricalChanges.test_httpcore_forwarding_reaches_incompatible_constructor_example`。

[Ora 和 python-dotenv 的独立评测](docs/arch4docs.md#ora-和-python-dotenv-的独立评测) 用终端交互、配置加载和工具迁移检验首次修订。评测只读取下列版本及其历史中的文件，不执行上游程序。

| 来源 | 版本 | 该版本的上游许可 |
| --- | --- | --- |
| [p-map](https://github.com/sindresorhus/p-map/tree/0efc93a561d6b6953153eca1b610d3cf3488a95d) | 0efc93a | [MIT](https://github.com/sindresorhus/p-map/blob/0efc93a561d6b6953153eca1b610d3cf3488a95d/license) |
| [Hatch](https://github.com/pypa/hatch/tree/8ba1ac26edf0f088dc5d4efd69d8c70cd33c1737) | 8ba1ac2 | [MIT](https://github.com/pypa/hatch/blob/8ba1ac26edf0f088dc5d4efd69d8c70cd33c1737/LICENSE.txt) |
| [pipx](https://github.com/pypa/pipx/tree/0804e40807c333b5fac3a3432747054ae26eed91) | 0804e40 | [MIT](https://github.com/pypa/pipx/blob/0804e40807c333b5fac3a3432747054ae26eed91/LICENSE) |
| [p-retry](https://github.com/sindresorhus/p-retry/tree/ac3c4cdb7f015e1f71825e4274e2323a49b615eb) | ac3c4cd | [MIT](https://github.com/sindresorhus/p-retry/blob/ac3c4cdb7f015e1f71825e4274e2323a49b615eb/license) |
| [Pydantic Settings](https://github.com/pydantic/pydantic-settings/tree/533010f0509559a6d4bc44ea72f721e69e23f77b) | 533010f | [MIT](https://github.com/pydantic/pydantic-settings/blob/533010f0509559a6d4bc44ea72f721e69e23f77b/LICENSE) |
| [p-limit](https://github.com/sindresorhus/p-limit/tree/a8a6fbec4e0e866d6d779b10889bb4f5567e70eb) | a8a6fbe | [MIT](https://github.com/sindresorhus/p-limit/blob/a8a6fbec4e0e866d6d779b10889bb4f5567e70eb/license) |
| [HTTP Core](https://github.com/encode/httpcore/tree/10a658221deb38a4c5b16db55ab554b0bf731707) | 10a6582 | [BSD-3-Clause](https://github.com/encode/httpcore/blob/10a658221deb38a4c5b16db55ab554b0bf731707/LICENSE.md) |
| [Ora](https://github.com/sindresorhus/ora/tree/413994cb92cc3e895203ac02dae7aa7b75c01e76) | 413994c | [MIT](https://github.com/sindresorhus/ora/blob/413994cb92cc3e895203ac02dae7aa7b75c01e76/license) |
| [python-dotenv](https://github.com/theskumar/python-dotenv/tree/3343253353f8a1a3acef6b2563c8f9a5d3206a4c) | 3343253 | [BSD-3-Clause](https://github.com/theskumar/python-dotenv/blob/3343253353f8a1a3acef6b2563c8f9a5d3206a4c/LICENSE) |
| [globby](https://github.com/sindresorhus/globby/tree/65adddf6caaae5bffa4bfbc662dfe0572a1acaf9) | 65adddf | [MIT](https://github.com/sindresorhus/globby/blob/65adddf6caaae5bffa4bfbc662dfe0572a1acaf9/license) |
| [Python-Markdown](https://github.com/Python-Markdown/markdown/tree/448dda53d37dc8ff897bce96a35aeb444cf3fcdc) | 448dda5 | [BSD-3-Clause](https://github.com/Python-Markdown/markdown/blob/448dda53d37dc8ff897bce96a35aeb444cf3fcdc/LICENSE.md) |
| [Ky](https://github.com/sindresorhus/ky/tree/1feef4d0774c3704a5bf1e36f3c9f4e10367b72a) | 1feef4d | [MIT](https://github.com/sindresorhus/ky/blob/1feef4d0774c3704a5bf1e36f3c9f4e10367b72a/license) |
| [Uvicorn](https://github.com/encode/uvicorn/tree/2a9369d442e16d565f51f70d3520dfd7cfcbc87b) | 2a9369d | [BSD-3-Clause](https://github.com/encode/uvicorn/blob/2a9369d442e16d565f51f70d3520dfd7cfcbc87b/LICENSE.md) |
| [p-queue](https://github.com/sindresorhus/p-queue/tree/7f272ab5ff2254c0dc2537b7977e88ede1cd55e8) | 7f272ab | [MIT](https://github.com/sindresorhus/p-queue/blob/7f272ab5ff2254c0dc2537b7977e88ede1cd55e8/license) |
| [Starlette](https://github.com/encode/starlette/tree/a82d6354056b4a4e6454d95868677077b7fbb60d) | a82d635 | [BSD-3-Clause](https://github.com/encode/starlette/blob/a82d6354056b4a4e6454d95868677077b7fbb60d/LICENSE.md) |
| [HTTPX](https://github.com/encode/httpx/tree/26d48e0634e6ee9cdc0533996db289ce4b430177) | 26d48e0 | [BSD-3-Clause](https://github.com/encode/httpx/blob/26d48e0634e6ee9cdc0533996db289ce4b430177/LICENSE.md) |
| [MkDocs](https://github.com/mkdocs/mkdocs/tree/bb7e8b62185b11d9f59bb7f50b13c15134f62f8a) | bb7e8b6 | [BSD-2-Clause](https://github.com/mkdocs/mkdocs/blob/bb7e8b62185b11d9f59bb7f50b13c15134f62f8a/LICENSE) |
| [阮一峰《ECMAScript 6 入门教程》](https://github.com/ruanyf/es6tutorial/tree/d27a751258f25cb4d27de70161d3bcd7fe19251e) | d27a751 | [CC BY-NC 4.0（署名、非商业性使用）](https://github.com/ruanyf/es6tutorial/blob/d27a751258f25cb4d27de70161d3bcd7fe19251e/README.md) |
| [Commander.js](https://github.com/tj/commander.js/tree/6d7d1143f1a681dae2116f216cf255212a6208f8) | 6d7d114 | [MIT](https://github.com/tj/commander.js/blob/6d7d1143f1a681dae2116f216cf255212a6208f8/LICENSE) |
