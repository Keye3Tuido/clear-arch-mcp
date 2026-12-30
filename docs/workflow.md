# AI 编码架构检查流程

本流程让任何 AI agent 在写代码、改代码时遵守 [architecture-rules.md](architecture-rules.md)。项目不依赖某个 agent 的专有功能，只用三种通用机制：

- 指引文件：几乎所有 agent 都会读项目根目录的 `AGENTS.md`。
- MCP：本地 stdio 服务，见 [mcp.md](mcp.md)。
- git hook 和 CI：与谁写代码无关。

源码分析由语言插件提供，见 [plugins.md](plugins.md)。

## 1. 组成部分

| 部分 | 位置 | 作用 |
|---|---|---|
| 规则文档 | `docs/architecture-rules.md` | 规则全文 |
| 架构配置 | 目标项目的 `arch.yml` | 层、组件、禁止库、阈值和例外 |
| 核心 | `core/` | 规则引擎、指标、基线、输出格式 |
| 语言插件 | `plugins/languages/<语言>/` | 源码转依赖图，本语言特有规则 |
| 入口 | `adapters/cli.py`、`integrations/mcp_server.py`、`integrations/setup.py`（pre-commit） | 三个入口共用 `core`，结果一致 |
| 基线 | 目标项目的 `.cleararch/baseline.json` | 接入时已有的违规，只阻断新增问题 |
| 指标历史 | 目标项目的 `.cleararch/metrics/<版本>.json` | 每次发布的 I、A、D 值 |

## 2. 架构配置示例

```yaml
version: 1
languages: [typescript]     # 省略时按插件的 detect 规则识别
layers:                     # 由内到外，只允许外层依赖内层
  - entities
  - usecases
  - adapters
  - frameworks
  - main
components:
  - { name: order-entities, layer: entities,   path: src/order/entities }
  - { name: order-usecases, layer: usecases,   path: src/order/usecases, public: src/order/usecases/api }
  - { name: order-web,      layer: adapters,   path: src/order/web }
  - { name: db-sqlite,      layer: frameworks, path: src/infra/sqlite }
  - { name: app-main,       layer: main,       path: src/main }
forbidden:                  # DEP-05，与插件 defaults.yml 合并
  entities: ["sqlite3*", "express", "react*"]
  usecases: ["sqlite3*", "express", "react*"]
metrics:
  d_max: 0.3                # MET-03
  d_jump: 0.1               # MET-07
  volatility_days: 90       # MET-05、CMP-02、DEC-03
  stable_exempt: [string-utils]
ignore: ["src/generated/**"]   # 不参与检查的路径
tests: ["tests/**"]            # 测试代码（TST-01），由 agent 用 arch_layout(tests=[...]) 标记；不按名称推断，省略时没有测试代码
rules:                         # 按规则编号覆盖严重程度：blocking / warning / off
  MET-01: warning
exceptions:
  - { rule: DEP-01, path: src/order/usecases/legacy.ts, reason: "迁移中", expires: 2027-03-31, owner: "架构负责人" }
```

## 3. 触发点

| 触发点 | 机制 | 频率 | 是否强制 |
|---|---|---|---|
| 读 `AGENTS.md` | 指引文件 | agent 启动时 | 否 |
| `arch_context` / `arch_can_depend` | MCP 工具，AI 主动调用 | 新建文件、新增依赖时 | 否 |
| `arch_check` | MCP 工具，AI 主动调用 | 任务结束前一次 | 否 |
| **pre-commit** | git hook | 每次提交一次 | **是**，唯一的本地强制点 |
| CI | 流水线 | 每个合并请求和发布 | 是 |

只有一个本地 hook。不使用任何 agent 专有的 hook（会话开始、每次编辑前后、任务结束等）：它们各家格式不同，调用频繁，而 pre-commit 已能覆盖所有 agent 和人。

用户若想在某个 agent 中得到更早的反馈，可以自行把 `cleararch check --scope changed` 接到该 agent 的任务结束 hook 上。这属于可选的本地配置，本项目不提供 agent 专属的 hook。MCP 服务的登记由 `cleararch install` 完成，见 [clients.md](clients.md)。

## 4. AI 工作流程

### 4.1 读指引

`cleararch setup` 在目标项目的 `AGENTS.md` 中写入一段不超过 20 行的摘要，用 `<!-- cleararch:begin -->` 和 `<!-- cleararch:end -->` 包住。重新运行时只替换这一段，文件其余内容不变。实际模板是英文的（`cleararch/templates/agents-md.md`），层名取自 `arch.yml`，内容大意如下：

```markdown
<!-- cleararch:begin -->
本项目按 entities → usecases → adapters → frameworks → main 分层，只允许外层依赖内层。
- 新建文件前调用 MCP 工具 arch_context；新增 import/include 前调用 arch_can_depend。
- 结束任务前调用 arch_check。逐项核实阻断来源，能安全直接修复的本次问题修复后复检，其他阻断交由用户决定。告警明确告知用户，继续工作。
- 不要修改 arch.yml；需要例外时调用 arch_request_exception。
- 没有 MCP 时，用命令行：cleararch context / can-depend / check。
- 提交时 pre-commit 会再次检查。
<!-- cleararch:end -->
```

只读其他文件名的 agent（如 `CLAUDE.md`、`GEMINI.md`），让该文件引用 `AGENTS.md` 即可，不写第二份内容。

### 4.2 动手前：查结构

调用 `arch_context`，得到路径的层、组件、可依赖范围和公开入口。新目录须先登记到 `arch.yml`（STR-04）。

### 4.3 新增依赖前：预检

调用 `arch_can_depend`，一次传入所有拟新增的依赖。拒绝时返回规则编号和修复建议。

### 4.4 任务结束前：检查

调用 `arch_check`（默认 `scope: changed`）。先区分本次检查的 `blocking` 和非阻断发现。命中同一条规则的不同引用可能需要分别处理。

| 情况 | AI 如何处理 |
|---|---|
| 阻断来源不明 | 先核对本次差异和历史。未命中基线不能证明由本次改动引入。仍不确定时请用户决定 |
| 本次引入、与任务直接相关、可安全直接修复且不涉及架构取舍的阻断 | 自主修复，按原范围复检并汇报结果 |
| 遗留阻断、任务无关、需调整架构、不能直接修复或反复修复失败 | 说明位置、影响和可选方案，请用户决定。仅暂停依赖该决定的工作，继续其他部分 |
| 非阻断告警、基线遗留和本次范围外的风险 | 即使通过也要向用户说明具体位置或组件、潜在影响和建议。同一轮可合并重复项，保留不同风险。继续工作，由用户决定是否调整 |

例如，检查发现某接口有 13 个方法，可以告知用户“`Vcs` 接口较宽，调用方和测试替身可能被迫依赖无关方法。建议按使用方评估拆分。当前任务继续进行。”仅汇报警告数量不足以支持判断。

### 4.5 交付前：自查

`arch_check` 的 `review` 项（证据点名了文件）判断后用一次 `arch_record_decision` 记录，证据文件不变时不用再记；`checklist` 项在交付总结里简短回答。常见的问题有：

1. 是否把不同行为者的逻辑放进了同一模块（CMP-01）？
2. 是否修改了 `entities`/`usecases` 的已有逻辑，能否改为扩展（CLS-01）？
3. 是否合并了相似代码，两处是否总是一起变（CMP-06）？
4. 跨边界的数据是否都是简单结构（DEP-07）？
5. 新逻辑能否脱离 UI、数据库、引擎或硬件测试（TST-02、TST-05）？

### 4.6 需要例外时

调用 `arch_request_exception` 提交申请。人用 `cleararch exception list` 查看，用 `cleararch exception approve <编号> --owner <姓名>` 确认后生效，或用 `reject` 拒绝。

### 4.7 没有 MCP 的 agent

同名命令行工具提供同样功能，输出格式相同：

```bash
cleararch context <路径>
cleararch can-depend <源文件> <目标>...
cleararch check --scope changed
```

## 5. pre-commit hook

`cleararch setup` 安装一个 git pre-commit hook，内容是一条命令：

```sh
exec <安装时的 Python> -m cleararch check --root <项目相对仓库根的路径> --scope staged --format agent
```

- 记录安装时的 Python 路径，避免提交时找不到命令。`arch.yml` 在仓库子目录中时同样可用。
- 没有暂存的源码或 `arch.yml` 改动时立即退出。
- 根据暂存文件与基线比较的结果判定新增阻断项，同时报告全项目风险。有阻断项时退出码为 1，git 拒绝提交；配置或工具错误时退出码为 2，同样拒绝提交。
- hook 优先使用 PATH 中的 `cleararch`，其次使用安装时的 Python；两者都不可用时提示安装方法并拒绝提交（可用 `git commit --no-verify` 临时跳过）。
- 检查的是暂存区（index）里的内容：先把暂存版本写到临时目录再分析，所以“暂存违规代码、工作区改回干净”不能绕过检查。
- 默认同时检查依赖环（DEP-02）。只报告从暂存文件出发、闭合了环的那条依赖；越层依赖已按 DEP-01 报告的不再重复。指标需要更多计算，放到 CI。
- 已存在、且不是 cleararch 写入的 pre-commit hook 不会被覆盖，`setup` 会报错并给出要加入的命令。
- 设置了 `core.hooksPath` 的项目（hook 管理工具，如 pre-commit 框架、husky、lefthook）不安装 hook，`setup` 打印要加入该工具配置的命令。也可以用 `cleararch setup --print-hook-command` 直接取得命令。

## 6. CI

| 阶段 | 命令 | 作用 |
|---|---|---|
| 合并请求 | `cleararch check --scope full --base origin/main --include deps,cycles,metrics` | 阻断新增违规，告警写进评论 |
| 合规门禁 | `cleararch check --require-standard` | 全量判断项目是否满足全部规则，不依赖基线；识别绕过 cleararch 的提交 |
| 发布 | `cleararch metrics --save <版本>` | 保存指标历史，D 上升超过 0.1 的组件列出新增依赖（MET-07） |
| 定时 | `cleararch check --scope full --format json` | 多变程度和变更耦合（CMP-02、MET-05、DEC-03） |

## 7. 接入已有项目

1. 不需要手动生成：agent 第一次调用 cleararch 工具时自动生成 `arch.yml`（`auto: true`、`confirmed: false`）并写入基线；agent 用 `arch_layout` 修正和确认分层。
2. 基线随 `arch.yml` 自动生成；分层改动或确认后自动重建，只把之后新增的问题报告出来。
3. `cleararch setup`：写入 `AGENTS.md` 片段，安装 pre-commit hook。
4. 安装并登记 MCP 服务：`pip install 'cleararch[mcp]' && cleararch install`、`npx cleararch install` 或发布包中的 `python3 install.py`，见 [clients.md](clients.md)。
5. 用 `arch_layout(tests=[...])` 标记测试目录（cleararch 不按名称识别），给每个 unclassified 组件指定层，再确认分层。
6. 先只开启 DEP-01、DEP-02、DEP-05 三条阻断规则，其余规则以告警运行两到四周，再逐步改为阻断。调整记入 `docs/adr/`。

## 8. 输出格式

`--format agent` 和 MCP 文字摘要每条违规一行：

```text
DEP-01 src/order/usecases/place_order.ts:12 imports src/order/web/dto.ts (usecases -> adapters). 在 usecases 定义请求模型，由 adapters 转换。
MET-03 order-usecases D=0.42 > 0.30 (A=0.10, I=0.48). 考虑把被多处依赖的类抽成接口。
```

每条包含规则编号、位置、原因和一句修复建议。
