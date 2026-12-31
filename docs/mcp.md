# MCP 服务设计

## 1. 为什么用 MCP，以及 MCP 管不到什么

MCP 适合做 AI 的主要入口。支持本地 stdio MCP 的 agent 和 IDE 插件都能接入同一个服务进程，不用为每个 agent 单独写集成。已知客户端的配置位置和自动登记方法见 [clients.md](clients.md)，不支持 MCP 的 agent 改用同名命令行工具。

MCP 只能提供工具，不能强制 AI 调用。AI 可能跳过检查直接提交。所以强制检查放在与 agent 无关的两个位置：

| 层 | 作用 | 是否依赖 agent |
|---|---|---|
| 指引文件（`AGENTS.md` 等） | 告诉 AI 规则和工具 | 否，纯文本 |
| MCP 服务 | AI 查询结构、预检依赖、检查改动 | 否，标准协议 |
| git pre-commit hook | 唯一的强制点，人和任何 AI 提交时都检查 | 否 |
| CI | 完整检查和指标，最终兜底 | 否 |

三个入口（CLI、MCP、git hook）调用同一个核心库，检查结果完全一致。

```text
            ┌──────────── core（规则、指标、基线）────────────┐
            │                                                 │
   CLI  ────┤                                                 ├──── 语言插件
   MCP  ────┤          infra/plugins.py（插件协议）           │    plugins/languages/*
 git hook ──┘                                                 │
            └─────────────────────────────────────────────────┘
```

## 2. 设计原则

1. 服务提供九个工具。代码和文档共用上下文、预检、检查和复核入口。
2. `arch_rule` 标注为只读。涉及项目的工具可初始化或维护配置。`arch_organize` 标注为可能改写文件，执行前须核对预览及操作授权。
3. **无状态**：每次调用显式传入 `project_root`，服务不保存会话。新版 MCP 规范已去掉协议层会话，并把 roots 标为弃用，所以不依赖它们获取项目目录。
4. **结构化输出**：每个工具声明 `outputSchema`，同时返回结构化结果和一段简短文字摘要，兼容只读文字的客户端。
5. **资源都有工具入口**：规则文本也通过 resources 提供，但部分客户端不支持 resources 和 prompts，所以同样的内容都能用工具取到。
6. 默认使用本地 stdio。版本检查可在[客户端配置](clients.md)中关闭。分析输入限于项目，导出时可明确指定项目外的全新目录。
7. **可预测**：相同输入得到相同输出，违规按文件和行号排序。错误以 `isError` 结果返回，附带下一步该做什么。
8. **复用分析结果**。默认按改动范围报告本次问题，同时做全项目严格评估。同一生产依赖图上的指标只计算一次。

## 3. 工具

| 工具 | 只读标注 | 用途 |
|---|---|---|
| `arch_context` | 否 | 查询组件、规则、符号和文档单元 |
| `arch_can_depend` | 否 | 写依赖前批量预检 |
| `arch_check` | 否 | 检查改动或全量，同时报告遗留问题 |
| `arch_metrics` | 否 | 组件 I、A、D 和区域判断 |
| `arch_rule` | 是 | 按编号查规则全文和修复建议 |
| `arch_layout` | 否 | 修正组件的层或公开入口，标记测试代码，确认分层 |
| `arch_record_decision` | 否 | 将复核结论、文档关系写入项目决策日志 |
| `arch_request_exception` | 否（只写申请文件） | 提交例外申请，等人确认 |
| `arch_organize` | 否 | 预览或执行单份知识文档的局部整理 |

### 3.1 `arch_context`

项目含文档时，`architecture.documents` 提供定义、提及、已解析引用、待核对候选及反向影响。用 `paths` 选择文件或目录。`query` 可以是普通词句，或用 `:42` 定位包含第 42 行的单元。返回的 `units[].hash` 和指定代码路径的 `code[].hash` 可用于记录语义关系。用法见 [Arch4Docs 指南](arch4docs.md)。

查询单份文档的具体行时，`unit_impact` 追踪相关单元和使用方，`impact` 保留整文件范围。将 `architecture.documents.next_offset` 作为 `doc_offset` 传回相同查询，可逐页获取文档结果。

若该段包含可识别的限额、默认值、条件句或情态句，`architecture.documents.proposition_review` 提供原文字段、未解析范围和同主题候选。对照结果单独使用 `proposition_review.next_offset` 翻页。字段差异需要结合原文核实，见[按原句核对约束](arch4docs.md#按原句核对约束)。

`proposition_review.items[].constraint` 比较同一适用范围内的数值约束。`relation` 从选中句指向对照句，`other_preserves_source` 反向检查对照句是否蕴含原数值限制。未知时该字段为 `null`，`reason` 给出原因。见[判断修改会放宽还是收紧数值约束](arch4docs.md#判断修改会放宽还是收紧数值约束)。

`selected[].role` 和 `items[].other.role` 标记事实、约束、承诺、默认值、示例或未判断用途。跨用途比较返回未知并列出类型差异。此类型不决定来源权威。见[识别句子的用途并判断数值限制](arch4docs.md#识别句子的用途并判断数值限制)。

变更使依赖证据过期或明确的使用链接失效时，查看 `impact.review` 和 `unit_impact.review`。`additional` 给出有效依赖之外还需复核的文件数，`examples` 按离失效环节的步数展示路径。先核实失效位置，再沿路径检查下游。

日常开发沿用普通查询和变更检查。针对当前路径的直接约束、待复核关系和标识符线索见 `architecture.documents.maintenance`，跨文件影响见 `impact`。`possible_use` 只用于定位原文，不能据此自动改写。Agent 默认一并维护已核实受影响的内容，遵守项目规则和用户限定范围。

仅在规划整个知识库时传 `doc_plan=true`，省略 `query` 和 `doc_terms`。`architecture.documents.plan` 给出入口可达性、问题数量和按优先级排列的原文位置。用 `paths` 缩小范围，`doc_offset` 翻页。见[知识库规划](arch4docs.md#从整个知识库开始)。

选中代码声明行时，例如 `paths=["api.py"]`、`query=":1"`，可通过 `architecture.documents.occurrences` 查看[可能遗漏的说明](arch4docs.md#从代码声明查找可能遗漏的说明)。同名声明数量和证据类型帮助判断是否值得追踪。

同一概念有多种表述时，可省略 `query` 并传 `doc_terms=[["免费用户","免费账号"],["导出","下载"]]`。每组至少一个词须出现在同一单元。仅选择图中公开生产源码文件时检索项目文档，指定手册或目录可限制范围。用反引号精确查找行内标识符，例如 ``doc_terms=[["阻断","`blocking`"],["修复"]]``。匹配结果只供复核，使用范围、行号和分页方式见 [分组检索](arch4docs.md#查找同一问题的不同说法)。

输入：

```json
{ "project_root": "/abs/repo", "paths": ["src/order/usecases/place_order.ts"] }
```

输出每个路径的组件、层、可依赖的层和组件、组件公开入口、禁止库清单，以及一段不超过 10 行的规则提示。路径不属于任何组件时返回 `unregistered: true`；自动维护的项目会提示：建好文件后 cleararch 会登记它的目录，再用 `arch_layout` 指定层（STR-04）。`paths` 为空时返回整个项目的分层概览，用于会话开始。

可选 `query` 接受以空格分隔的标识符或命令名，如 `can_depend can-depend`。返回的 `matches` 包含定义、调用、测试和文档位置，最多 1200 个字符。按文本匹配，横线和下划线等价。跳过软链接、常见敏感文件和大文件，单文件上限 256 KiB，合计 16 MiB。没有命中时仍可按路径查询。项目准备和版本更新提示同时出现在 `notes` 和文本中。

### 3.2 `arch_can_depend`

输入：

```json
{
  "project_root": "/abs/repo",
  "source": "src/order/usecases/place_order.ts",
  "targets": ["src/order/web/dto.ts", "sqlite3", "src/order/entities/order.ts"]
}
```

目标可以按源码里的写法传入：`<x.h>`、`"../web/view.hpp"`、`@web/view`、`..db`、`com.acme.db.Repo`。核心交给语言插件的 `resolve` 解析后再判断。输出每个目标的 `allowed`、`rule`（拒绝时）、`fix` 和解析到的 `resolved` 路径。插件解析到的路径如果被忽略或缺少组件归属，预检返回 `allowed: false` 并说明无法验证。直接指定未注册的项目路径，或源文件、目标所在组件没有层（分层确认后）时返回 STR-04。源文件不属于任何组件时，每个目标都返回 STR-04 和处理提示，不报错。`arch.yml` 的 `tests` 中的文件可以依赖项目内任何代码，目标仍会解析，项目外路径照常拒绝。单个目标出错只影响该项，不让整次调用失败。

### 3.3 `arch_check`

`arch_context` 和 `arch_check` 都返回 `architecture`。先看实际依赖，再看项目规则给出的结论。客户端应当把以下情况和本次增量阻断分别汇报。

- `file_cycles` 是源码文件的强连通分组，`cycle_edges` 给出组内引用位置。分组按文件名排列，列表顺序不代表调用顺序。插件推断的头文件路径保留 `inferred_include` 标记。
- `component_edges` 每个方向给出一条引用证据，`component_cycles` 包含跨层的环。两者使用组件边界，不根据层级过滤。若全部跨组件依赖都落在同一层，`single_layer` 列出该层。此时层级顺序无法限制这些依赖，工具不会据此猜测哪个组件应当属于内层。
- `coverage.recognized` 统计本次范围内插件能识别的文件，包括知识文档。对照 `files_checked` 和 `coverage.skipped` 查看覆盖缺口。跳过的源码会产生 `COVERAGE` 告警。`coverage.included` 记录从自动排除项中纳入检查的改动，`coverage.unowned` 列出没有所属组件的生产源码，触发 STR-04。没有插件支持的语言不在分母中。
- 项目含文档时，完整评估中每项 `standard.assessment.rules[].arch4docs` 都说明该规则的适用依据。`DOC-LINK` 单独报告缺失、失效或歧义的目标。被引用文件、锚点或附件变化时，也会报告未修改文档中的相关问题。
- `coverage.unsupported` 按语言提供项目文件数量、例子和本次范围内的路径。非空时，按 `coverage.adapter_question` 向用户询问是否制作适配器，同一任务合并询问。不等待回复，不影响开发和已有检查。用户未回复即不制作。只有未支持的源码时，MCP 正常返回，`passed` 和预检的 `allowed` 为 `null`，表示未检查。CLI 对此提示返回 0。
- `coverage.complete` 标记本次范围是否存在已知缺口。`boundaries` 列出端点被排除、缺少组件或不在提取结果中的实际引用。`diagnostics` 保留插件诊断。静态依赖图无法证明运行时动态调用完整。
- `policy.blocking_total` 和 `policy.debt` 分别为项目严格规则的阻断数和其中的基线条数。上下文只预览规则，不执行全部历史评估。检查时另看 `standard.meets_standard` 和 `standard.findings`。新增事实提示不改变 `passed` 和基线。
- `submodules` 汇总范围命中的直接子模块。指定文件检查也会列出工作区有改动的直接子模块。工作区扫描当前检出内容，已有配置时统计其独立规则和基线，缺少配置时只分析文件依赖。暂存快照、缺少检出或扫描失败时给出原因。子模块结果不合并进主仓阻断数，完整复核仍需以子模块为项目根执行检查。


输入：

```json
{
  "project_root": "/abs/repo",
  "scope": "changed",
  "base": "HEAD",
  "files": [],
  "include": ["deps"],
  "full_assessment": false
}
```

- `scope`：`changed`（工作区相对 `base` 的改动，默认）、`staged`、`files`、`full`。
- `staged` 对暂存快照执行范围检查和全项目评估。没有暂存改动或只暂存了删除操作时，`files_checked` 为 0，全项目仍会报告快照里的问题。检查优先使用暂存的配置和基线，缺失时才使用本地对应文件。自动布局按暂存源码刷新。
- 暂存检查从原仓库读取提交记录、已保存的版本指标和复核决定，不把暂存结果写成已发布版本的指标。常规检查可识别轻量标签和附注标签。
- `include`：默认 `["deps", "cycles"]`，可加 `metrics`。显式请求的指标在改动范围为空时也会返回。全项目告警仍在严格评估中列出。`changed`、`staged` 范围下只报告从改动文件出发的环边。
- 输出 `blocking`、`warnings`、`baseline_hits`（本次范围内命中基线的数量）、`self_review`（需要记录结论的复核规则编号）和 `notes`。
- `user_report` 在缩减明细前汇总主仓和子模块的实际覆盖、阻断和基线数量、循环、未核实引用和单层约束缺口。默认响应超过 64,000 字节时，MCP 只展示明细样例，在 `detail_totals` 按字段路径标明原长度。检查和判定仍使用完整集合。需要完整规则明细、指标与 `evidence_files` 的客户端请传 `full_assessment: true`。
- 复核使用规则直接提供的项目相对路径。客户端请读取 `review[].files`，无需解析提示文字。即使证据预览省略部分条目，复核仍涵盖所有相关文件。文件名中的空格、加号和方括号按原样处理。
- `standard.assessment` 逐条评估 52 条规则。其中 `review` 是证据点名了具体文件、需要 agent 判断并用 `arch_record_decision` 记录结论的规则，每项带 `files`；`checklist` 是没有文件证据的笼统问题，在交付总结里回答即可。已记录的结论在证据文件不变时一直有效，`arch_check` 不再要求复核；评估失败时 `self_review` 退回固定的 5 条。
- `blocking` 为空才算通过。工具本身只报告结果，是否允许提交由 git hook 决定。
- `standard`：与增量检查无关的全量判断，不使用基线，未确认的分层按已确认处理。字段包括 `meets_standard`、`blocking_total`、`debt`（基线中的问题数）、`suspicious_debt`（创建后才加入基线、且对应文件也在创建后改过的条目）、`edited_outside_cleararch`、`unlogged_layer_changes` 和 `problems`。判断依据来自 git 历史，而不是只依赖 cleararch 自己写的状态文件，所以绕过 cleararch 的提交也能被识别。判断时不使用例外、降级规则和自定义忽略规则（见 `waived`、`weakened_settings`），`unclassified_components` 和 `unlogged_config_changes` 非空时也不算达标。

默认评估始终检查稳定依赖、主序列距离、痛苦区及无用区。命令行和 MCP 文本均展示触发的规则。机器客户端应读取本次范围的 `blocking`、`warnings`，全项目的 `standard.findings`、`standard.assessment.rules`、`standard.problems`，以及说明未能分析内容的 `notes` 和 `standard.assessment.error`（若有）。语义判断仍由复核和清单承担。评估异常会明确显示警告。

`metrics.volatility_days` 控制历史窗口，默认 90 天。只统计当前生产源码的非合并提交，每次提交每个组件记一次。超过 30 个文件的提交只计频率。

CMP-02 和 CMP-05 只统计当前能归属到组件的生产文件，排除测试和忽略项。两个文件共同修改至少 3 次，且占两者中修改次数较少者的至少一半，才算频繁共同变更。所有符合条件的文件对都参与计算。跨组件文件对超过半数时，CMP-02 告警并列出这些跨组件文件对。

CMP-02 和 DEC-03 同时报告共同变更次数和当前生产依赖路径。每对文件按直接依赖、仅间接依赖、未发现静态路径三类互斥计数。完整评估中对应的 CMP-02 指标为 `cross_pairs_with_direct_dependency`、`cross_pairs_with_indirect_dependency` 和 `cross_pairs_without_path`。未发现路径时仍需核对数据格式、插件协议等隐式约定。发版提交和合法的依赖方向也可能触发历史指标。

历史指标损坏时 MET-07 会指明版本，其他规则继续评估。保存指标或更新架构报告失败会在 `notes` 中说明。

MET-05 结合窗口内变更和本次改动判断，无法读取历史时明确标记不确定性，`stable_exempt` 可豁免。DEC-03 对至少 3 次提交并且落入痛苦区、有至少 3 个其他组件的非工具类生产文件依赖或存在跨组件频繁共同变更的组件提示重构，优先列出痛苦区，再按提交数乘以依赖文件数排序。每个候选列出提交次数和调用文件数，有跨组件共同变更时还列出最频繁的一对文件。数字是工程启发式阈值。评估在调用检查时触发。

内置 Python 和 Arch4Docs 提取器共享进程内缓存，最多 8192 个文件、16 MiB 编码载荷。每次核对内容，文档引用会在当前项目清单上重新解析。决策索引保存在用户缓存目录的 `cleararch/decisions` 中，按日志重建。完整历史保留在项目中，查询时核对归档元数据。

MCP 日常检查（`changed` 和 `files`）默认不改写 ADR。要保持此前的每次刷新行为，请传 `refresh_adr: true`。全量检查和 `full_assessment: true` 默认刷新，`refresh_adr: false` 可关闭。暂存区快照不写 ADR。CLI 保留原有刷新行为。

关闭刷新并执行完整评估时，若已有 ADR，`standard.assessment.adr_stale` 表示保存内容是否与本次渲染一致。未比较时为 `null`。历史决策标出证据是否匹配，只有文件集合和文件摘要均一致才复用语义复核。普通增量检查不为比较快照额外扫描项目。

每次检查都展示失败和告警规则的摘要及逐条证据。`unchanged` 只标记重复告警。即使本次没有改动，`standard.findings` 也列出全项目严格检查发现的阻断项、告警和基线遗留，包含插件自定义规则。每项提供 `severity`、文件、行号、原因、修复建议和基线标记。相同文件和行号上的不同违规会分别显示。文本用 `baseline` 标出遗留问题，用 `project` 标出其他未在本次范围中列出的问题。

如果插件无法读取源码、遗漏已分配的文件或无法解析依赖，检查会在 `notes` 标明分析缺口。测试依赖图构建失败时，无法判断的测试规则会标为 `n/a`，已查明的其他风险仍会显示。命令行和 MCP 的依赖预检及指标输出也展示诊断信息。

MCP 和 CLI JSON 的 `guidance` 对象按结果提供处理指引，MCP 文本与 `--format agent` 输出相同提示。无相关发现时该对象为空。

- `guidance.blocking` 仅在本次 `blocking` 非空时出现。AI 核实来源，仅对本次引入、与任务直接相关、无架构取舍且可安全直接解决的问题自主修复并复检。其他阻断说明影响和选项，请用户决策，继续不受影响的工作。
- `guidance.report` 提醒 AI 向用户明确报告非阻断风险的位置、潜在影响和建议，即使 `passed=true` 也须告知。可合并同一轮中的重复告警，继续工作，调整由用户决定。两类提示可以同时出现。

默认情况下，`passed` 表示本次范围没有阻断项。CLI 使用 `--require-standard` 时还要求全项目达标，JSON 的 `passed`、文本结论和退出码遵循同一判定。详见[检查后的处理规则](workflow.md#44-任务结束前检查)。

无文件证据的清单按本次改动筛选，完整评估保留全部问题。组件仅被工具或打包代码引用时，DEC-03 仍会检查它是否与其他组件的非工具生产文件频繁共同变更。有此证据就列为重构候选，并展示最频繁的生产文件对，否则列入 `support_only`。结构指标仍统计所有依赖。

评估文档 `docs/adr/architecture-assessment.md`，上限 16 KiB。决策区从最近 100 条记录中选取最多 12 条不同规则的最新结论，长文本会缩略。版本指标只列出窗口内的 10 个版本和总数，仍可通过 `arch_metrics` 的 `compare_to` 指定更早版本。

决策和分层日志在下一次写入时按 64 KiB 分卷。当前卷仍使用 `.cleararch/decisions.jsonl` 和 `.cleararch/layout-log.jsonl`，旧卷保存在 `.cleararch/archive/<日志名>/` 下，默认随当前卷一并提交。项目另有约定时，遵循项目约定。首行的 `previous` 指向上一卷的 SHA-256，超长记录通过 `fragment` 和 `first` 分片。读取完整历史可用 `cleararch.core.history.newest(path)`，按时间倒序返回原记录。旧版工具只读取当前卷，请统一升级后使用分卷功能。复核仍匹配归档中的证据，展示上限不改变判断。

### 3.4 `arch_metrics`

输入 `project_root`、可选的 `components` 和 `compare_to`（已保存的版本号）。用 CLI 的 `cleararch metrics --save <版本>` 保存指定版本。输出组件的 Fan-in、Fan-out、I、Nc、Na、A、D、区域判断及 D 差值。缺少类型声明的文档组件没有可测的 A 和 D。

### 3.5 `arch_rule`

输入规则编号，如 `DEP-07`，或分组前缀，如 `DEP`。返回规则说明、检查方式，自动检查的规则还附带一个违规示例和修复方式（`example`、`how_to_fix`）。内容来自本项目的规则文档和 `cleararch/data/rule-examples.json`，均为本项目自写。

### 3.6 `arch_layout`

分层待确认、有未分类组件或组件依赖集中在单层时，查看 `architecture.layout_evidence`。每项列出组件、当前层、生产文件数、示例路径（`examples`）、依赖（`imports`）和被依赖方（`imported_by`）。结合示例源码核实职责。证据不足时保持待确认，继续开发。

自动配置中，如果有相互依赖的组件且所有参与依赖的已分层组件都在同一层，确认时需在 `updates` 中为每个参与依赖的已分层组件提供本组件的生产源码路径 `source` 和职责依据 `reason`。即使确认属实，只有孤立组件处在其他层也无法验证依赖方向，严格检查会标明未达标。STR-04 摘要按组件或目录汇总，完整检查保留逐文件记录。

C/C++ 优先按项目根目录或 `build/` 中的 `compile_commands.json` 解析每个编译单元的搜索路径。没有独立命令的头文件可参考同目录直接用引号引用它的源文件。仅靠文件名推断出的生产代码到测试头文件的依赖会列为诊断，依赖预检返回 `allowed=null`，严格检查不达标。已确认的测试依赖仍触发 TST-01。外部目录按搜索顺序参与匹配，外部文件不会记作项目内依赖。多目标解析有歧义时保留诊断，严格检查不达标。

旧版自动配置可能保留 `scripts/**`。核对这些脚本确实是入口后，可传 `updates=[{"component":"scripts","layer":"main"}]` 恢复该目录的检查并登记层级。其他忽略规则保留，常规扫描不主动移除过滤。

输入 `updates`（每项为 `component` 加 `layer` 或 `public`）、`tests`（测试目录或文件模式）和 `confirm`。只用于 `auto: true` 的 `arch.yml`。cleararch 不按名称识别测试代码，由 agent 用 `tests` 标记；被生产代码依赖的目录、有层的组件、覆盖某组件全部文件或全部源码的模式会被拒绝。会让未提交或创建后修改过的文件中的问题消失的修改也会被拒绝。每次修改记入 `.cleararch/layout-log.jsonl`。

### 3.7 `arch_record_decision`

复核 `scope=full` 的所有证据后，传 `full_project=true` 直接绑定全量证据。默认优先绑定本次改动，缺失的规则再查全量。

输入 `decisions`（每项为 `rule`、`decision`、可选的 `reason`），也可以只传一条 `rule` 和 `decision`。全部校验通过后一次写入 `.cleararch/decisions.jsonl`。普通复核绑定整条规则的证据文件及当前文档线索。返回 `recorded`（第一条）和 `recorded_all`。

文档判断在一项决定中附 `doc_relations` 或 `retire_doc_relations`，合计最多 64 条，必须填写 `reason`。这类决定只覆盖指定关系。该规则下的其他证据仍需复核。历史风险凭据必须单独提交。

文档端点默认用单元的 `hash` 校验整节。确认其他数值字段独立后，可在该端点传 `context="field"` 并把单元的 `field_hash` 用作 `hash`。需要反复比较同一参数时，`kind="scope"` 可将单项取值关联到一个分组标题，`partition` 指明互斥分组的依据。仅在契约明确时使用。详见 [Arch4Docs 判断范围](arch4docs.md#多份契约反复出现同名参数)。

**历史风险需要单独复核。** CMP-02 和 DEC-03 超过阈值时，先逐项向用户报告。严格检查通过且分析完整、没有实际违规时，规则可能附带 `review_token`。逐对核对变更原因、依赖方向和共享协议，验证修复后，才可在 `decisions` 的对应条目中原样传回该值，并填写结论和 `reason` 中的验证依据。存在未解决风险时保留告警。普通备注、缺少验证依据或旧的凭据均不能关闭告警。

每次检查都会重新计算指标并核对最近一次结论。匹配时返回 `status=info`、`observed_status=warn` 和 `review_state=reviewed`。逐项复核请读取完整结果，不能只凭缩减后的样例确认。暂存检查核对暂存快照。复核不影响其他规则、基线和退出码。

两条规则分别核对共同变更的文件对、次数、比例、统计窗口、相关分层及依赖路径上的源码，包括未在最短路径中展示的分支。DEC-03 还会核对候选组件及其生产文件。关联的文件、调用关系或候选集合变化时，重新告警。无关模块的提交、只改变展示顺序或提交总数的操作不会单独使复核失效。旧版凭据需要按新范围复核一次。

复核日志损坏时，检查会说明原因，保留规则明细，停止沿用旧结论，也不会向损坏的日志追加记录。请求刷新 ADR 时遇到无法读取的文件，会保留原文件和本次评估结果。上述情况及评估失败会令 `standard.meets_standard` 为 `false`，命令行使用 `--require-standard` 时返回非零退出码。日常检查仍按本次阻断项决定 `passed`。

### 3.8 `arch_request_exception`

输入规则编号、路径、原因和建议的到期日期。服务把申请写入 `.cleararch/requests/<编号>.yml`，不修改 `arch.yml`。人用 `cleararch exception list` 查看，用 `cleararch exception approve <编号> --owner <姓名>` 或 `reject` 处理。批准时先校验加入例外后的 `arch.yml`，校验不通过则不做任何修改（规则文档第 13 节）。审批命令只在 CLI 中提供，不通过 MCP 暴露。这个工具标注 `readOnlyHint: false`、`destructiveHint: false`，客户端可按自身策略要求审批。

### 3.9 `arch_organize`

传 `project_root` 和相对路径 `path` 取得预览。默认动作包括相邻段落去重和术语加链。可用 `start_line`、`end_line` 限定行，或用 `output_dir` 指定全新导出目录。核对原文、`changes` 与 `resources` 后，在授权范围内用相同参数附上 `apply_token` 执行。令牌失效时重新预览。具体动作、章节顺序和保护边界见 [Arch4Docs](arch4docs.md)。

文档或附件迁移后，单独使用 `actions=["repair"]`。`moves` 指定核实过的新旧路径映射，只处理本页内能定位且原目标已缺失的链接。

跨文档去重时，先核实权威和适用范围。用 `actions=["centralize"]`、`start_line` 和 `canonical` 把一处普通副本替换为指向现有权威章节的引用。详见[集中维护](arch4docs.md#让重复规则只在一处维护)。

## 4. 资源与提示

| URI | 内容 |
|---|---|
| `cleararch://rules` | 规则文档全文 |
| `cleararch://rules/{id}` | 单条规则，内容同 `arch_rule` |

`arch4docs` 提示让当前 Agent 先核实信息范围和阅读顺序，再判断关系、预览和复检。可选的 `instructions` 用于补充本次整理约束。客户端不支持提示时，可直接向 Agent 描述任务并调用相同工具。

提示 `arch_self_review`：给出交付前自查的五个问题，并附上 `arch_check` 返回的相关规则。不支持 prompts 的客户端从 `arch_check` 的 `self_review` 字段拿到同样内容。

## 5. 服务说明（instructions）

服务在握手结果中附一段简短说明，内容是：

1. 新建文件或进入陌生目录前调用 `arch_context`。
2. 新增 import / include 前调用 `arch_can_depend`。
3. 结束任务前调用 `arch_check`，按照 `guidance` 区分直接修复复检、请求用户决策和继续工作时的风险告知。
4. 判断 `review` 项并用一次 `arch_record_decision` 记录；`checklist` 和告警写进交付说明。
5. 分层未确认时，依据源码用 `arch_layout` 修正能核实的组件和测试目录。保留无法核实的 unclassified 组件，说明缺口，继续任务。
6. 不要手改 `arch.yml`，需要例外时调用 `arch_request_exception`。

## 6. 接入方式

所有支持本地 stdio MCP 的客户端使用同一组参数，只是配置文件格式不同：

```text
command: cleararch
args:    ["mcp"]
```

`cleararch setup` 只做与 agent 无关的事：生成 `arch.yml` 草稿、写入指引文件片段、安装 git pre-commit hook。`cleararch install` 把服务登记到已检测到的客户端配置中，见 [clients.md](clients.md)。核心和服务本身不依赖任何客户端。

## 7. 实现选择

- 核心和插件宿主用 Python 3.10+ 标准库实现，不引入第三方依赖，便于在各平台安装。
- MCP 服务是一个薄适配层（`cleararch/integrations/mcp_server.py`），使用 MCP 官方 Python SDK，固定为 `mcp==2.3.0`（MIT 许可）。SDK 是可选依赖，用 `pip install 'cleararch[mcp]'` 安装，只在运行 `cleararch mcp` 时需要。新旧两代协议的兼容由 SDK 处理，尚未用真实客户端逐个验证。
- 语言插件通过子进程和 JSON 协议调用，可以用任何语言编写（见 [plugins.md](plugins.md)）。
- 项目通过 GitHub Releases、PyPI 和 npm 发布。可用 `uvx --from 'cleararch[mcp]' cleararch mcp` 直接启动。

## 8. 测试

- 每个工具有协议级测试：用 SDK 的客户端连接服务，校验 `outputSchema`、只读标注和错误格式。
- 用样例工程做端到端测试，覆盖每条阻断规则至少一个违规样例和一个通过样例。
- 同一样例工程分别跑 CLI、MCP 和 git hook，三者结果必须一致。
