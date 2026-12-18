# cleararch 的工作原理

本文说明 cleararch 做什么、什么时候生效、对哪些项目生效、检查什么范围、用哪些检查来评估，以及哪些规则不自动检查和原因。

## 1. 一句话概括

cleararch 把“只允许外层依赖内层”这类架构规则变成可以自动判断的检查。AI agent 写代码时通过 MCP 工具调用它，提交代码时由 git hook 再检查一次。它还能独立判断整个项目当前是否满足规则，这个判断不依赖任何人维护的记录。

## 2. 什么时候生效

| 时机 | 触发方式 | 做什么 |
|---|---|---|
| 安装一次 | `pip install 'cleararch[mcp]' && cleararch install`、`npx cleararch install` 或解压发布包后运行 `python3 install.py` | 复制到用户目录，把 MCP 服务登记到本机已装的 agent，把使用说明写入各 agent 的全局指引文件 |
| agent 会话开始 | agent 启动 MCP 服务 | 后台按 PyPI、npm、GitHub Releases 的顺序查询新版，取最新版本，校验摘要后安装，下次启动生效 |
| agent 第一次在某项目里调用工具 | 任一工具调用 | 项目没有 `arch.yml` 时自动扫描源码、推断分层、生成 `arch.yml` 和基线 |
| agent 每次调用工具 | 任一工具调用 | 按源码目录刷新 `arch.yml`：新目录登记为组件，没有源码的目录移出 |
| agent 写代码前 | `arch_context`、`arch_can_depend` | 查询所在层和允许的依赖，新增导入前预检 |
| agent 结束任务前 | `arch_check` | 检查本次改动，给出阻断项和告警，判断项目整体是否达标，逐条评估 52 条规则并更新 ADR；需要语义判断的规则分两类：证据点名了文件的列入 `review`，agent 判断后用一次 `arch_record_decision` 记录；笼统问题列入 `checklist`，在交付总结里回答 |
| 提交时（可选） | 在项目里运行一次 `cleararch setup` 后的 pre-commit | 检查暂存区内容，有阻断项就拒绝提交 |
| CI（可选） | `cleararch check --require-standard` | 不达标即失败 |

agent 按全局指引自己调用这些工具，不需要用户输入命令。只有 pre-commit 和 CI 需要人决定是否开启，因为它们会拦截提交和合并。

## 3. 对哪些项目生效

- **语言**：内置 C、C++、Python、Java、JavaScript、TypeScript 插件，其他语言可按 [plugins.md](plugins.md) 的协议自行编写插件。
- **项目根目录**：从传入的目录向上找 `arch.yml`，最多找到 git 仓库顶层。没有 `arch.yml` 时，只在 git 仓库顶层或含构建文件（`CMakeLists.txt`、`package.json`、`pyproject.toml` 等）的目录中创建，避免在家目录这类位置生成文件。
- **子模块**：git 子模块是独立项目。主仓库自身没有源码时不生成 `arch.yml`，并返回各子模块的路径，提示 agent 改为检查子模块。
- **不在 git 中的项目**：可以检查，但增量检查会退化为全量检查，也无法利用提交历史识别绕过行为。

## 4. 检查什么范围

- **文件**：在 git 仓库中，取已跟踪文件和未被忽略的新文件；不在 git 中时，遍历目录并跳过隐藏目录和常见依赖、构建目录。只分析插件声明的源码类型。
- **自动忽略**：顶层的 `docs`、`tools`、`scripts`、`build`、`vendor`、`third_party` 等目录，以及任意层级的第三方、`generated`、`node_modules` 目录。
- **测试代码**：不按目录名或文件名识别。agent 用 `arch_layout(tests=[...])` 把测试目录或文件模式写进 `arch.yml` 的 `tests`；标记前，测试目录是一个普通组件。测试代码不按层检查，也不计入组件指标和依赖环，但生产代码不能依赖它（TST-01）。被生产代码依赖的目录、有层的组件、覆盖某个组件全部文件或全部源码的模式，都不能标记为测试。0.4.x 按名称写进 `ignore` 的 `tests/**` 等模式会自动迁移到 `tests`。
- **组件**：按目录划分。每个含源码的顶层目录是一个源码根，跳过只有一个子目录的路径层级，把含源码的子目录作为组件；子目录名本身表示层时（如 `order/entities`、`order/web`）再细分一级。
- **分层**：由内到外是 entities、usecases、adapters、frameworks、main，另有 unclassified。层按目录名中的关键词推断，例如 `domain`、`contracts` 归为 entities，`service` 归为 usecases，`controller` 归为 adapters，`platform`、`view`、`db` 归为 frameworks。推断不出的组件归为 unclassified，其中的源文件报 STR-04（分层确认前为告警，确认后阻断），直到 agent 用 `arch_layout` 给它指定层或标记为测试。分层确认后新出现的目录也登记为 unclassified，所以新建目录不能绕开层规则；`arch_can_depend` 对涉及这类组件的依赖同样返回 STR-04。
- **内层的 I/O**（Python）：entities、usecases 直接调用 `open()`、读取环境变量（`os.environ`、`os.getenv`）报 DEP-05 并阻断；用 `Path.read_text()` 等方法读写文件在评估里列为 DEP-05 告警，请 agent 判断是否移到适配器。
- **检查粒度**：
  - 增量检查（默认）只分析改动文件。
  - 全量检查分析全部文件。
  - 依赖环和指标需要整个依赖图，所以总是全量计算，但增量检查只报告从改动文件出发的环。

## 5. 怎么检查

```text
源码 ──语言插件──> 依赖图 ──核心──> 按规则判断 ──> 阻断 / 告警 / 提示
       (子进程 JSON)   导入、类型、             对照 arch.yml、
                       new/继承/注解            基线和 git 历史
```

1. **解析源码**：语言插件作为子进程运行，只做源码级解析，不编译。它输出四类信息：
   - 文件之间的依赖：import、include、require 等；
   - 对外部库的引用；
   - 类型定义，以及是否为抽象类型；
   - `new`、继承和注解（装饰器）的使用位置。

   插件无法解析的内容，例如宏 include、运行时才确定名字的动态导入、语法错误的文件，会作为提示返回，不会被悄悄跳过。
2. **归入组件**：每个文件归入路径最长的匹配组件。
3. **按规则判断**：见第 6 节。
4. **区分新旧问题**：接入时把已有问题记入基线 `.cleararch/baseline.json`，之后只报告新增问题。
5. **输出结果**：每条问题都包含规则编号、文件和行号、原因和一句修复建议。

## 6. 通过哪些检查来评估

### 6.1 自动检查、默认阻断的规则

| 规则 | 检查什么 | 怎么判断 |
|---|---|---|
| STR-04 | 源码都属于有层的组件 | 文件不属于任何组件，或所属组件是 unclassified，且不是测试代码；分层确认前为告警 |
| DEP-01 | 只允许外层依赖内层 | 依赖的源组件层次比目标组件更靠内 |
| DEP-02 | 没有依赖环 | 在组件依赖图和同一组件内部的目录依赖图上找强连通分量，每个环报告一条，列出环上的所有依赖 |
| DEP-04 | 内层不创建外层的类 | `new X`，或 Python 中调用导入的类，且 X 声明在更外层的组件中 |
| DEP-05 | 内层不引用禁止的库，不直接做 I/O | 外部引用与该层禁止库清单中的通配模式匹配（C/C++ 头文件名不区分大小写）；Python 内层直接调用 `open()` 或读取环境变量 |
| DEP-08 | 只通过公开入口访问其他组件 | 目标组件设置了 `public`，但被引用的文件不在公开入口内 |
| DEP-10 | 内层不继承、不标注框架类型 | 继承的基类或使用的注解来自内层禁止的库 |
| TST-01 | 生产代码不依赖测试代码 | 非测试文件依赖了 `arch.yml` 的 `tests` 中的文件 |
| EMB-03 | 内层不出现平台条件编译（C/C++） | 内层文件的 `#if`/`#ifdef` 中出现 `_WIN32`、`ARDUINO` 等平台宏 |
| EXC-01 | 过期的例外重新生效 | 例外的到期日期已过 |

### 6.2 自动检查、默认告警的规则

| 规则 | 检查什么 |
|---|---|
| CLS-02 | 内层按具体类型分支，如 `dynamic_cast`、`instanceof` |
| MET-01 | 稳定依赖：依赖方的 I 应不小于被依赖方 |
| MET-03 | 组件离主序列的距离 D 超过上限（默认 0.3） |
| MET-05 | A 和 I 都小于 0.3 且组件仍有变更，历史未知时保守提示 |
| MET-06 | 组件落在无用区：A 和 I 都大于 0.7 |

指标的算法：

- Fan-in 是组件外依赖本组件的文件数，Fan-out 是本组件依赖外部的文件数。
- I = Fan-out / (Fan-in + Fan-out)。
- A = 抽象类型数 / 类型总数。
- D = |A + I − 1|。

指标只告警，不阻断。原因是实体层这类组件天然是“被很多组件依赖、自身很具体”的形态，D 接近 1 往往是合理的设计。

### 6.3 “是否达标”的独立判断（`standard`）

增量检查回答的是“这次改动有没有引入新问题”，它依赖基线和 `arch.yml`。`standard` 回答另一个问题：**整个项目现在是否满足全部规则**。为了让这个回答不被动态维护的状态左右，它这样判断：

- 全量检查，不使用基线。基线里的问题算作债务，不算达标。
- 不使用 `arch.yml` 里会放松检查的设置：例外、降低的规则级别、自定义忽略规则一律不生效。层的顺序和内层的禁止库清单用 cleararch 的默认值。
- 不信任仓库里的任何记录文件，只依据 git 历史和当前代码。具体做法是把 `arch.yml` 的每个已提交版本和工作区版本依次比较，找出削弱规则的修改：
  - 调整层顺序、删掉禁止库；
  - 删掉仍有源码的组件、放宽公开入口；
  - 关闭自动维护、降低规则级别、新增忽略规则；
  - 把分层改回未确认；
  - 会掩盖现有问题的改层。

  分层确认之前的修改是在审核推断结果，不算违规；已经改回去的修改也不算。
- 历史被压平、无法证明某个层经过审核时，如果组件的层和目录名推断的不同，就按目录名的层再检查一遍，多出问题即判为不达标。
- 分层未确认、存在 unclassified 组件时，都不算达标。

达标的条件：全量检查没有阻断项，分层已确认，没有未分层的组件，也没有在 cleararch 之外削弱规则。

### 6.4 防止 agent 掩盖问题

agent 能自己修改分层，所以自动步骤都做了限制：

- **重建基线**：只接受 `arch.yml` 创建之前就已提交、且之后没改过的文件里的问题。agent 正在改的文件，以及创建之后提交的文件，里面的问题都不会进入基线。依赖环只要有一个文件属于这两类，就不进入基线。
- **改分层、公开入口和测试标记**：如果某次修改会让这两类文件中的问题消失，`arch_layout` 拒绝执行，提示 agent 修改代码或申请例外。把生产代码标记为测试也会被拒绝（规则见第 4 节）。
- **例外**：agent 只能通过 `arch_request_exception` 提交申请，由人用 CLI 批准。即使批准了，例外覆盖的问题仍然计入 `standard`。

## 7. 52 条规则逐条评估

每次 `arch_check` 都会在 `standard.assessment` 中逐条评估 [architecture-rules.md](architecture-rules.md) 里的全部 52 条规则。规则按能否从代码结构判断，分成三类处理：

| 类型 | 含义 | 结果 |
|---|---|---|
| `auto` | 能从代码结构直接判断 | `pass` 或 `fail`，附证据（文件:行号） |
| `measure` | 没有唯一答案 | 报告相关指标和特征。超过阈值时为 `warn`，否则为 `info`，并写入 ADR |
| `semantic` | 需要理解代码含义 | `review`：给 agent 一个具体问题，附上能找到的结构证据 |

`semantic` 类规则的问题会出现在 `arch_check` 的输出里（`review` 列表，以及文字摘要中的 `review <规则>: <问题>`）。agent 判断后，用 `arch_record_decision` 记录结论。结论写入 `.cleararch/decisions.jsonl`，并汇总到 ADR。只有证据里点名了具体文件的规则才列入 `review`，要求记录结论；没有文件证据的笼统问题列入 `checklist`，在交付总结里简短回答即可，不用记录。`arch_record_decision` 可以用 `decisions` 列表一次记录多条。记录时保存证据文件的摘要，之后只要这些文件没有变化，`arch_check` 就不再要求复核这条规则；任一证据文件改动后重新列出，改动其他文件不影响。测试文件（`arch.yml` 的 `tests`）可以依赖任何生产代码，`arch_can_depend` 对它们直接放行。

### 7.1 每条规则怎么评估

| 规则 | 类型 | 依据 |
|---|---|---|
| DEP-01、02、04、05、08、10，STR-04，TST-01，EMB-03 | auto | 第 6.1 节的阻断规则 |
| DEP-03 依赖反转 | auto | 有越层依赖即失败；同时统计内层接口数，以及由外层实现的内层接口数 |
| DEP-06 依赖抽象 | measure | 内层跨组件依赖中，目标文件只含具体类型的数量（实体除外） |
| DEP-07 跨边界只传简单数据 | auto + semantic | 内层函数签名用了更外层的类型时判失败（只认该文件实际导入的类型）；用例签名直接传实体时，交给 agent 判断 |
| DEP-09 不绕层访问 | auto | adapters 直接依赖 frameworks 时判失败 |
| DEP-11 横跨变更走扩展点 | semantic | 列出内层的类型分支和平台分支，请 agent 判断是否把同一个条件复制到了多处 |
| CMP-01 SRP | semantic | 列出类型或方法较多的文件，请 agent 说明这些文件服务于哪些使用者 |
| CMP-02 CCP | measure | 最近 90 天的 git 提交中经常一起改的文件对，以及其中跨组件的比例 |
| CMP-03 ISP | measure | 每个接口的方法数，8 个及以上的报告为宽接口 |
| CMP-04 REP | measure | 是否有版本文件和变更日志 |
| CMP-05 拆分阶段 | measure | 组件数、各组件文件数、跨组件同改的比例 |
| CMP-06 真假重复 | semantic | 请 agent 说明被合并的两处代码是否总是因同一原因修改 |
| MET-01、03、05、06 | auto（告警） | 第 6.2 节 |
| MET-02 SAP | measure | 每个组件的 I、A、D；外层组件抽象度过高时告警 |
| MET-04 | measure | D 的均值、方差，以及超过一个标准差的组件 |
| MET-07 | measure | HEAD 有标签时自动保存该版本的指标，并与上一个保存的版本比较 D |
| CLS-01 OCP | semantic | 列出本次被修改的已有内层文件，请 agent 说明为什么不能改为扩展 |
| CLS-02 LSP | auto（告警） | 内层的 `dynamic_cast` 和 `instanceof` |
| CLS-03 接口命名 | auto + semantic | 内层接口名含技术词（Sql、Http、Redis……）时判失败，其余交给 agent 判断 |
| CLS-04 可变状态 | measure | 内层的模块级或静态可变变量 |
| STR-01 尖叫的架构 | measure | 组件名中技术性名称（controllers、utils……）的比例 |
| STR-02 按组件封装 | auto | 设置了公开入口的组件，以及绕过公开入口的引用 |
| STR-03 构建系统固化边界 | auto | 读取 CMake 的 `target_link_libraries` 和 npm workspaces，从内层链接到外层时判失败 |
| BND-01 谦卑对象 | measure | 视图、驱动目录中分支数 ≥ 10 的文件 |
| BND-02 展示器 | semantic | 列出展示器组件，请 agent 判断视图是否只负责显示 |
| BND-03 数据库网关 | auto | 内层出现 SQL 文本时判失败；ORM 库由 DEP-05 检查 |
| BND-04 Main | measure | main 层的类型数和分支数 |
| BND-05 不完全边界 | measure | 接口和它的全部实现都在同一个组件内的情况 |
| TST-02 测试不经外层 | measure | 只调用内层的测试文件数，以及经过外层的测试文件数 |
| TST-03 测试解耦 | measure | 测试引用组件内部的次数；依赖 8 个及以上生产文件的测试 |
| TST-04 测试 API 隔离 | auto | 生产组件中出现 `testing/`、`mocks/`、`fakes/` 等测试支持代码时判失败 |
| TST-05 可脱离平台测试 | measure | 没有测试的内层组件，以及内层与平台的耦合 |
| EMB-01、02、04 | auto | 检测到硬件或平台层时，硬件头文件、系统头文件、芯片扩展（`__attribute__((interrupt))` 等）出现在平台层以外即判失败；否则为 `n/a` |
| DEC-01 架构债务 | measure | 基线中的问题数、例外数、过期例外数 |
| DEC-02 推迟细节 | measure | 各层用到的外部库 |
| DEC-03 按变更速率划边界 | measure | 按配置窗口统计生产源码提交次数，结合痛苦区、传入依赖和共同变更提示重构 |
| DEC-04 YAGNI | measure | 无人实现也无人使用的接口、只有一个实现的接口 |
| DEC-05、06 服务与解耦模式 | measure | 可部署单元数（含 Dockerfile 或包定义的目录），以及据此判断的解耦模式 |

### 7.2 ADR

每次 `arch_check` 都会重写 `docs/adr/architecture-assessment.md`：

1. **背景**：本次评估的规则数，以及各状态的数量。
2. **结果**：每条规则的类型、状态和结论。`semantic` 规则每次改动都要重新判断，所以只写“见第 4 节”。
3. **指标和特征**：`measure` 规则的完整指标、证据和需要决定的问题，供没有唯一答案的决策参考。
4. **已记录的决定**：agent 和人通过 `arch_record_decision` 记录的结论。

ADR 内容只由代码和已记录的决定决定，不含时间戳，所以代码不变时文件也不变，适合随代码一起提交、在评审时查看差异。

## 8. 已知局限

- **源码级解析**：不展开 C/C++ 预处理（只跳过 `#if 0`），看不到运行时才确定的动态导入和反射。
- **层只按目录名推断**：`FeatModule`、`Mediator` 这类名字推断不出层，需要 agent 用 `arch_layout` 归类，再确认分层。
- **内层 I/O 检测只支持 Python**：C/C++、Java、JS、TS 只按禁止库清单检查，`process.env`、`System.getenv`、`fs` 这类调用还不会单独报告。
- **Python 和 JavaScript 的接口常常不显式声明**，所以 A 值只能作参考。
- **例外一律不算达标**，因为仅凭仓库内容无法证明某个例外确实经过人工审批。

## 9. 本项目自身的结构

cleararch 自己也用 cleararch 检查，并且满足 `standard`：

| 组件 | 层 | 内容 |
|---|---|---|
| `cleararch/domain` | entities | 规则、指标、`arch.yml` 的解析与生成、数据模型，只用标准库，不读写文件，不运行子进程 |
| `cleararch/core` | usecases | 检查、维护配置、基线、例外、合规判断；通过 `core/ports.py` 定义的接口使用 git 和插件 |
| `cleararch/adapters` | adapters | 命令行和输出格式 |
| `cleararch/infra` | frameworks | git 命令、插件子进程、文件列表，实现 `ports` 中的接口 |
| `cleararch/integrations` | frameworks | MCP 服务、安装器、更新、客户端配置、git hook |
| `cleararch/plugins` | frameworks | 各语言插件 |
| `cleararch/__init__.py`、`wiring.py`、`commands.py` | main | 组装：把 infra 接到 ports，把 MCP、安装等命令挂到 CLI |

`domain` 的 D 等于 1，会触发 MET-03 和 MET-05 告警。它被所有组件依赖，自身不依赖任何组件，而且全是具体类型。这是实体层的正常形态，所以只作为告警保留。
