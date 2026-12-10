# 语言插件设计

`archcheck` 分为通用核心和语言插件两部分。核心不认识任何语言，只处理统一格式的依赖图。每种语言在 `plugins/languages/<语言>/` 下独立实现，负责把源码转成这种依赖图。

## 1. 目录结构

```text
archcheck/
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
└── docs/
    └── clients/               # 各 agent 登记 MCP 的写法，每个客户端一页
```

本项目不包含任何 agent 专属代码。`docs/clients/` 只是配置说明，删掉它不影响任何功能。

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

核心把请求写到插件的标准输入，从标准输出读一个 JSON 文档。退出码非 0、超时（默认 60 秒）或输出格式不对都按错误处理。`plugin.yml` 中以 `./` 开头的命令必须位于插件目录内，`.py` 文件用当前 Python 以隔离模式运行。插件搜索顺序：环境变量 `ARCHCHECK_PLUGIN_PATH` 中的目录，然后是内置的 `plugins/languages/`。

请求：

```json
{ "api": 1, "root": "/abs/repo", "files": ["src/order/usecases/place_order.cpp"] }
```

`files` 为 `null` 表示全量分析。核心只传入插件 `files` 模式匹配的文件，没有匹配时不调用插件。`checks` 的请求额外带 `config`（目前包含 `layers`）。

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

## 4. 各语言的首选实现方式

默认实现只用该语言自带的编译器或标准库，不依赖第三方分析工具。需要更精确的结果时，插件可以可选地调用用户已安装的外部工具，但不得把它作为必需依赖。

| 插件 | 默认 extract 实现 | 可选的外部工具 |
|---|---|---|
| cpp | 读 `compile_commands.json`，用编译器预处理输出或 libclang 取 `#include` 和类定义；另读 CMake target 依赖（STR-03） | 无 |
| typescript | 用 TypeScript 编译器 API 解析 `import`，读 `package.json` 的 `exports` | 第三方依赖分析器 |
| python | 用标准库 `ast` 解析 `import` | 无 |
| java | 解析 `import` 和类型声明 | JDK 自带的 `jdeps` |
| go | 调用 `go list -json` | 无 |

## 5. 第三方工具与许可证

- 插件只在运行时调用用户自行安装的外部工具，仓库中不复制、不打包它们的源码或二进制文件。
- 每个插件的 README 列出所调用工具的名称、官方地址和许可证。
- 新增插件时，核对所调用工具的许可证是否允许以这种方式使用，并在合并请求中写明。
- 插件的实现、测试样例和默认配置须独立编写，不得从其他项目复制代码、规则集或文档。详见 [sources.md](sources.md)。

## 6. 新增语言

1. 复制一个现有插件目录作为起点，修改 `plugin.yml`。
2. 实现 `extract`，让 `tests/` 中的样例工程输出预期的依赖图。
3. 运行 `archcheck plugin verify <目录>`，校验输出格式和协议版本。
4. 只有确需本语言特有规则时才实现 `checks`。
