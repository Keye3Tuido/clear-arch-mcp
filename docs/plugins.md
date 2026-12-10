# 语言插件设计

`cleararch` 分为通用核心和语言插件两部分。核心不认识任何语言，只处理统一格式的依赖图。每种语言在 `plugins/languages/<语言>/` 下独立实现，负责把源码转成这种依赖图。

## 1. 目录结构

```text
cleararch/
├── core/                      # 与语言无关，只用 Python 标准库
│   ├── model.py               # 依赖图、违规、指标等数据结构（最内层）
│   ├── yamlsubset.py          # arch.yml / plugin.yml 用的 YAML 子集解析
│   ├── config.py              # 读取并校验 arch.yml
│   ├── rules.py               # STR-04、DEP-01/02/05/08、EXC-01
│   ├── metrics.py             # Fan-in、Fan-out、I、A、D、区域和历史比较
│   ├── baseline.py            # 基线读写，只报告新增问题
│   ├── plugin_host.py         # 发现、调用插件，校验插件输出
│   ├── gitchanges.py          # 只读地列出改动和暂存文件
│   └── service.py             # 三个入口共用的用例：context、can_depend、check、metrics
├── adapters/                  # 三个入口，共用 core，结果一致
│   ├── cli/                   # 命令行和输出格式
│   ├── mcp/                   # 本地 stdio MCP 服务，见 mcp.md
│   └── githook/               # pre-commit 入口
├── plugins/
│   └── languages/
│       ├── cpp/
│       ├── typescript/
│       ├── python/
│       ├── java/
│       └── go/
├── templates/
│   ├── agents-md.md           # 写入目标项目 AGENTS.md 的规则摘要
│   └── ci/                    # CI 示例
└── docs/                      # 含 clients.md：已知客户端的配置位置和手动登记方法
```

核心和 MCP 服务不依赖任何 agent。唯一与客户端有关的代码是 `adapters/clients.py`：安装器用它把 MCP 服务登记到已检测到的客户端配置里，只改配置文件，删掉它不影响检查功能。

本项目自己也遵守这套规则：`core/model.py` 和 `core/rules.py` 是内层，`core/service.py` 是用例层，`plugin_host.py`、`gitchanges.py` 和 `adapters/*` 是适配器，`plugins/languages/*` 是框架与驱动层。核心通过 `plugin_host` 定义的接口调用插件，插件不得引用核心内部代码，只依赖公开的数据格式。

## 2. 单个语言插件的内容

```text
plugins/languages/cpp/
├── plugin.yml          # 插件清单
├── extract             # 可执行入口：源码 → 统一依赖图 JSON
├── checks              # 可选：本语言特有的规则检查
├── defaults.yml        # 本语言默认的禁止库清单、平台宏模式等
├── tests/              # 用小型样例工程验证 extract 和 checks 的输出
└── README.md           # 依赖的外部工具、安装方式和许可证
```

`plugin.yml` 示例：

```yaml
name: cpp
version: 0.1.0
api: 1                          # 插件协议版本，核心据此判断兼容性
files: ["*.c", "*.cc", "*.cpp", "*.h", "*.hpp"]
detect: ["CMakeLists.txt", "compile_commands.json"]
extract: ./extract
checks: ./checks                # 可省略
requires:                       # 用户自行安装，插件只调用不打包
  - { tool: clang, min: "15" }
```

## 3. 插件协议

核心用子进程调用插件，参数和输出都走标准输入输出，插件可以用任何语言编写。

核心把请求写到插件的标准输入，从标准输出读一个 JSON 文档。退出码非 0、超时（默认 60 秒）或输出格式不对都按错误处理。`plugin.yml` 中以 `./` 开头的命令必须位于插件目录内，`.py` 文件用当前 Python 以隔离模式运行。插件搜索顺序：环境变量 `CLEARARCH_PLUGIN_PATH` 中的目录，然后是内置的 `plugins/languages/`。

请求：

```json
{ "api": 1, "root": "/abs/repo", "files": ["src/order/usecases/place_order.cpp"] }
```

核心总是传入明确的文件列表：先统一列出项目文件，再按插件的 `files` 模式和 `priority` 把每个文件只分给一个插件，没有分到文件时不调用插件。`checks` 的请求额外带 `config`，包含 `layers`、`components` 和 `forbidden`。

**extract**：输出依赖图，路径一律是相对项目根目录的 POSIX 路径，越出项目的路径会被拒绝：

```json
{
  "api": 1,
  "files": [{ "path": "src/order/usecases/place_order.cpp" }],
  "deps": [
    { "from": "src/order/usecases/place_order.cpp", "to": "src/order/web/dto.h", "line": 12, "kind": "include" }
  ],
  "symbols": [
    { "file": "src/order/usecases/order_repo.h", "name": "OrderRepo", "abstract": true }
  ],
  "external": [
    { "from": "src/order/usecases/place_order.cpp", "name": "sqlite3.h", "line": 3 }
  ]
}
```

- 传入文件列表时只分析这些文件及其直接依赖，用于增量检查。
- `symbols.abstract` 按规则文档第 6 节的统计口径判断，供核心计算 A 值。
- `external` 是项目外的库引用，供核心匹配禁止库清单（DEP-05）。

**checks**：输出本语言特有的违规，格式与核心违规相同：

```json
[{ "rule": "EMB-03", "file": "src/order/usecases/sync.cpp", "line": 40, "message": "平台宏 PLATFORM_X 出现在 usecases 层" }]
```

适合放在 `checks` 中的规则：DEP-04（内层构造外层类型）、DEP-10（继承框架基类）、CLS-02（类型判断）、EMB-01 到 EMB-04。分层、依赖环、指标、基线等通用规则一律由核心实现，插件不重复实现。

extract 还可以输出两个可选字段：

- `uses`：`{"from", "line", "kind", "name", "to" | "external"}`，`kind` 为 `new`、`extends` 或 `annotation`。核心据此检查 DEP-04（内层创建外层类）和 DEP-10（内层继承或标注禁止库中的框架类型）。内置插件都会输出。
- `notes`：`{"file", "line", "message"}`，说明插件看不到的内容，比如宏定义的 include 目标、名字在运行时才确定的动态导入。核心把它们放进检查结果的 `notes`，不阻断。

**resolve**（可选）：`arch_can_depend` 用它把 agent 将要写进源码的说明符解析成项目文件或外部库名，这样别名、include 目录、相对路径和点分模块名都按插件的真实规则判断。请求为 `{"api": 1, "root": ..., "from": "<源文件>", "specs": [...]}`，输出为：

```json
{ "api": 1, "results": [ { "spec": "@web/view", "file": "src/web/view.ts" },
                         { "spec": "<Windows.h>", "external": ["windows.h"] } ] }
```

内置插件都实现了 `resolve`。没有实现时，核心按项目路径或库名判断。

## 4. 各语言的首选实现方式

内置插件都用 Python 标准库实现，不调用编译器或第三方工具，所以不需要先构建项目。代价是只做源码级解析，局限写在各插件源码的说明里。C/C++ 和 JS/TS 各自共用一个分析模块（`_cfamily.py`、`_jsfamily.py`），通用辅助函数在 `_common.py`。

| 插件 | 依赖来源 | 抽象类型 | 本语言规则（checks） |
|---|---|---|---|
| `c` | `#include`；目录取自 `compile_commands.json` 的 `-I`/`-iquote`/`-isystem`，没有时用项目根、`src` 和所有 `include` 目录 | 只含函数指针的结构体 | EMB-03 平台宏、CLS-02 |
| `cpp` | 同 `c`，`priority: 10`，与 `c` 同时启用时由它分析 `.h` | 只含纯虚函数（可带虚析构）的类 | EMB-03 平台宏、CLS-02 `dynamic_cast`（告警） |
| `python` | `ast` 解析 `import`，含相对导入和字面量参数的 `importlib.import_module`；源码根为项目根、`src`、`lib` | 继承 `Protocol`/`ABC`、`ABCMeta` 或有 `@abstractmethod` | 无 |
| `java` | `import`（含 `*` 和 `static`；`*` 只计入文件实际用到的类）、同包类引用、全限定名，按全项目的包名索引解析，不依赖目录布局 | `interface`、`abstract class` | CLS-02 `instanceof`（告警） |
| `typescript` | `import`/`export from`/`require`/`import()`；`tsconfig.json` 的 `baseUrl` 和 `paths`；`.js` 说明符匹配同名 `.ts` | `interface`、`abstract class` | CLS-02 `instanceof`（告警） |
| `javascript` | 同上，读 `jsconfig.json` | 无显式接口，A 值仅供参考 | CLS-02 `instanceof`（告警） |

解析路径时逐级核对真实文件名的大小写，所以在 macOS、Windows 这类大小写不敏感的文件系统上，`Order` 不会被误当成 `order.py`。C/C++ 的外部头文件名统一转为小写，include 路径中的 `\` 按 `/` 处理，`#if 0` 块被跳过。JS/TS 跟随 `tsconfig.json` 的相对 `extends`，字符串和成员调用（`obj.require(...)`）中的伪导入不计入。Java 还识别代码中的全限定类型引用（如 `new com.acme.db.Repo()`）。

项目外的引用作为 `external` 输出，同时给出包名（如 `react`、`@scope/pkg`、`sqlalchemy`）和完整名称，`forbidden` 中两种写法都能匹配。平台相关的 EMB-03 和 CLS-02 只作用于 `arch.yml` 中设置了 `forbidden` 的层。

核心先统一列出项目文件（git 仓库内为已跟踪和未忽略的文件），再按插件的 `files` 模式和 `priority` 把每个文件只分给一个插件。

## 5. 第三方工具与许可证

- 插件只在运行时调用用户自行安装的外部工具，仓库中不复制、不打包它们的源码或二进制文件。
- 每个插件的 README 列出所调用工具的名称、官方地址和许可证。
- 新增插件时，核对所调用工具的许可证是否允许以这种方式使用，并在合并请求中写明。
- 插件的实现、测试样例和默认配置须独立编写，不得从其他项目复制代码、规则集或文档。详见 [sources.md](sources.md)。

## 6. 新增语言

1. 复制一个现有插件目录作为起点，修改 `plugin.yml`。
2. 实现 `extract`，让 `tests/` 中的样例工程输出预期的依赖图。
3. 运行 `cleararch plugin verify <目录>`，校验输出格式和协议版本。
4. 只有确需本语言特有规则时才实现 `checks`。
