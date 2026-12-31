# 语言插件设计

语言插件负责从文件提取依赖、声明和可定位的事实。ClearArch 在合并后的项目图上解析跨语言引用，执行规则并组织复核。

## 遇到未支持的语言

ClearArch 按常见源码扩展名盘点项目，并逐个核对可用插件的 `files` 声明。已安装并启用的自定义插件优先。没有可用插件时，报告语言、数量和示例路径，由开发助手一次询问是否需要制作适配器。继续运行，无需等待回复。未回复视为不制作，不安装，也不授予项目插件信任。未知扩展名不直接推断为代码。`.m` 在有 Objective-C 导入或声明证据时标记为 Objective-C，否则保留歧义。

项目仅有未支持源码时没有可用的检查结果，工具返回原因和适配器询问，不创建空配置。混合项目继续检查已支持部分。配置的 `languages` 未启用某个已安装插件时，请核对配置，无需重复制作。

## 自定义插件

运行 `cleararch plugins` 查看目录和实际选用的插件。每个插件占一个子目录，至少包含 `plugin.yml` 和清单指定的提取程序。CLI 和 MCP 使用同一套查找规则。同名插件按下表顺序选第一个，名称取自清单中的 `name`。

| 优先级 | 位置 | 适用范围 |
|---|---|---|
| 1 | 环境变量 `CLEARARCH_PLUGIN_PATH` 指向的目录 | 保留已有显式配置。多个目录在 macOS 和 Linux 上用 `:` 分隔，Windows 上用 `;` 分隔 |
| 2 | `<项目根>/.cleararch/plugins/<插件名>/` | 信任后只在当前项目生效，可随仓库共享 |
| 3 | `<ClearArch 用户目录>/plugins/<插件名>/` | 个人插件，自动发现，无需设置环境变量 |
| 4 | 安装包内的 `cleararch/plugins/languages/<语言>/` | 内置插件 |

例如，在 macOS 和 Linux 上，个人插件的清单默认放在 `~/.local/share/cleararch/plugins/my-lang/plugin.yml`。设置了 `XDG_DATA_HOME` 时使用该目录下的 `cleararch`，Windows 默认使用 `%LOCALAPPDATA%\cleararch`。`CLEARARCH_HOME` 可指定其他用户目录，建议使用项目外的绝对路径。若项目和用户目录重叠，位于项目内的用户插件目录不会自动加载。

插件能以当前用户的权限执行程序。只把可信插件放入用户目录或显式配置的路径。使用项目插件时，先检查 `.cleararch/plugins/` 中的清单、脚本和依赖，再由本人在项目根目录运行以下命令。

```sh
cleararch plugins              # 查看当前使用的插件和来源
cleararch plugins trust        # 信任这个项目的插件，包括此路径下后续的改动
cleararch plugins untrust      # 撤销授权，保留插件文件
```

三个命令均支持 `--root <项目路径>`。授权按项目的实际路径记录在用户目录的 `plugin-trust/` 中，不写进仓库。换电脑、移动项目或使用另一个工作树后需要重新授权。请在复用原路径或切换到不可信分支前撤销授权。未授权时会提示跳过项目插件，并继续查找其他来源。若 `arch.yml` 指定的语言没有可用插件，会明确报错。

增删插件或变更授权后，下一次检查就会重新选择插件。暂存检查使用已授权工作区的插件分析 Git 暂存快照。插件目录内的实现文件不参与业务源码检查。若不同名称的插件匹配同一文件，仍按插件的 `priority` 和语言选择规则分配。

普通升级和重装会保留外部插件和授权。以前手动放进 `versions/<版本>/` 的插件需要自行移出，旧版本清理时可能删除这些文件。`cleararch uninstall --purge` 会删除整个用户目录，包括个人插件和信任记录。

## 1. 目录结构

```text
cleararch/
├── domain/                    # entities：规则、指标、只读输入接口、检查结果
├── core/                      # usecases：解析与生成配置、组装依赖图、检查、基线、例外、合规判断
│   └── ports.py               # 用例需要的 Git、插件、文件列表和存储接口
├── adapters/                  # adapters：命令行和输出格式
├── infra/                     # frameworks：git、插件子进程、文件列表，实现 ports
├── integrations/              # frameworks：MCP 服务、安装、更新、客户端配置、git hook
├── plugins/
│   └── languages/             # c、cpp、python、java、javascript、typescript、swift、arch4docs
├── wiring.py、commands.py     # main：把 infra 接到 ports，把外层命令挂到 CLI
└── __init__.py
```

核心和 MCP 服务不依赖任何 agent。唯一与客户端有关的代码是 `integrations/clients.py`，安装器用它登记 MCP 服务，只改配置文件。

本项目自己也遵守这套规则，并用 cleararch 检查自身，分层见 [how-it-works.md](how-it-works.md#9-本项目自身的结构)。核心通过 `core/ports.py` 的接口调用插件；插件是独立进程，不引用核心代码，只依赖公开的数据格式。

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

可选的 `exclude` 是文件模式列表。带 `/` 的模式匹配项目相对路径，其他模式只匹配文件名。例如 Arch4Docs 用它排除自动生成的评估报告、CMake 和依赖清单。

## 3. 插件协议

核心用子进程调用插件，参数和输出都走标准输入输出，插件可以用任何语言编写。

核心把请求写到插件的标准输入，从标准输出读一个 JSON 文档。退出码非 0、超时（默认 60 秒）或输出格式不对都按错误处理。`plugin.yml` 中以 `./` 开头的命令必须位于插件目录内，`.py` 文件用当前 Python 以隔离模式运行。搜索顺序见[自定义插件](#自定义插件)。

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
- `external` 是项目外的库引用，供核心匹配禁止库清单（DEP-05）。另有两类特殊名称由核心直接判为内层 DEP-05：`builtins.open`（直接打开文件）和 `os.environ`、`os.getenv` 等（读取环境变量）。目前只有 Python 插件输出它们，其他语言插件可以按同样的名称上报。

**checks**：输出本语言特有的违规，格式与核心违规相同：

```json
[{ "rule": "EMB-03", "file": "src/order/usecases/sync.cpp", "line": 40, "message": "平台宏 PLATFORM_X 出现在 usecases 层" }]
```

适合放在 `checks` 中的规则：DEP-04（内层构造外层类型）、DEP-10（继承框架基类）、CLS-02（类型判断）、EMB-01 到 EMB-04。分层、依赖环、指标、基线等通用规则一律由核心实现，插件不重复实现。

extract 还可以输出两个可选字段：

- `uses`：`{"from", "line", "kind", "name", "to" | "external"}`，`kind` 为 `new`、`extends` 或 `annotation`。核心据此检查 DEP-04（内层创建外层类）和 DEP-10（内层继承或标注禁止库中的框架类型）。内置插件都会输出。
- `facts`：`{"file", "line", "kind", "detail"}`，供规则评估使用的结构事实。`kind` 包括 `signature`、`mutable_state`、`branches`、`sql`、`type_switch` 和 `file_io`（内层的 `Path.read_text()` 等文件读写，DEP-05 告警）。
- `notes`：`{"file", "line", "message"}`，说明插件看不到的内容，比如宏定义的 include 目标、名字在运行时才确定的动态导入。核心逐条放入检查结果的 `notes`，不阻断。提取器应在 `files` 中列出每个已分配的文件。核心会标出漏列的文件。内置提取器遇到源码读取失败时给出文件名和失败原因。

**resolve**（可选）：`arch_can_depend` 用它把 agent 将要写进源码的说明符解析成项目文件或外部库名，这样别名、include 目录、相对路径和点分模块名都按插件的真实规则判断。请求为 `{"api": 1, "root": ..., "from": "<源文件>", "specs": [...]}`，输出为：

```json
{ "api": 1, "results": [ { "spec": "@web/view", "file": "src/web/view.ts" },
                         { "spec": "<Windows.h>", "external": ["windows.h"] } ] }
```

插件继续返回 JSON。宿主将结果转换为内部的 `Resolution`，分别表示文件路径、推断标记、歧义候选或外部库。解析结果可以用 `"inferred": true` 标记推断路径。多个候选无法区分时，返回 `{"spec":"device.h","ambiguous":["a/device.h","b/device.h"]}`。预检返回 `allowed: false` 和候选路径，不分配违规编号。正式检查通过 `notes` 报告文件、行号和候选，不为歧义引用创建依赖边。

内置插件都实现了 `resolve`。没有实现时，核心按项目路径或库名判断。

## 4. 各语言的首选实现方式

内置插件都用 Python 标准库实现，不调用编译器或第三方工具，所以不需要先构建项目。代价是只做源码级解析，局限写在各插件源码的说明里。C/C++ 和 JS/TS 各自共用一个分析模块（`_cfamily.py`、`_jsfamily.py`），通用辅助函数在 `_common.py`。

| 插件 | 依赖来源 | 抽象类型 | 本语言规则（checks） |
|---|---|---|---|
| `c` | `#include`；目录取自 `compile_commands.json` 的 `-I`/`-iquote`/`-isystem`，还会查找 `src`、项目根和 `include` 目录，缺少可用搜索路径时按唯一后缀推断引号引用 | 只含函数指针的结构体 | EMB-03 平台宏、CLS-02 |
| `cpp` | 同 `c`，`priority: 10`，与 `c` 同时启用时由它分析 `.h` | 只含纯虚函数（可带虚析构）的类 | EMB-03 平台宏、CLS-02 `dynamic_cast`（告警） |
| `python` | `ast` 解析 `import`，含相对导入和字面量参数的 `importlib.import_module`。依次查找项目根、`src`、`lib` 和当前脚本的源码根 | 继承 `Protocol`/`ABC`、`ABCMeta` 或有 `@abstractmethod` | 无 |
| `java` | `import`（含 `*` 和 `static`；`*` 只计入文件实际用到的类）、同包类引用、全限定名，按全项目的包名索引解析，不依赖目录布局 | `interface`、`abstract class` | CLS-02 `instanceof`（告警） |
| `typescript` | `import`/`export from`/`require`/`import()`；`tsconfig.json` 的 `baseUrl` 和 `paths`；`.js` 说明符匹配同名 `.ts` | `interface`、`abstract class` | CLS-02 `instanceof`（告警） |
| `javascript` | 同上，读 `jsconfig.json` | 无显式接口，A 值仅供参考 | CLS-02 `instanceof`（告警） |
| `swift` | 模块导入，隐式跨文件类型引用需复核 | 依据插件返回的类型声明 | 见 Swift 插件 |
| `arch4docs` | 文档单元、显式依赖、嵌入及经当前 Agent 确认的语义关系 | 缺少可测类型，A、D 不适用 | 合并后解析目标，报告 DOC-LINK |

### 文档和代码如何关联

Arch4Docs 提取 `doc.file`、`doc.unit`、`doc.definition`、`doc.mention`、`doc.anchor` 和 `doc.link`。每条事实带项目相对路径和起始行。单元保存范围、类型、章节和摘要，正文仍在原文件中。

内置适配器在预览和缓存写入前核对文件身份、摘要和声明的行数范围。文档单元按源文件顺序排列且互不重叠。新类型的事实只要保留合法的来源位置和对象格式，就能随图传递。结构校验失败时拒绝整个更新批次，避免把错误位置用于后续编辑。

代码插件可输出 `declaration` 事实。`detail.name` 是可见名称，比较参数时可附 `aspect`（`default` 或 `definition`）和字符串形式的 `value`。Python 插件只读取公共模块函数的默认参数和大写常量中的数字、布尔字面量，不执行表达式。类型仍从 `symbols` 读取，参数不纳入类型指标。

核心在图合并后绑定目标，生成 `doc.candidate` 和已记录的 `doc.relation`。候选项只提供核对位置。语义判断的输入、失效条件与整理方法见 [Arch4Docs 指南](arch4docs.md)。

### 路径与插件选择

解析路径时逐级核对真实文件名的大小写，所以在 macOS、Windows 这类大小写不敏感的文件系统上，`Order` 不会被误当成 `order.py`。C/C++ 的外部头文件名统一转为小写，include 路径中的 `\` 按 `/` 处理，`#if 0` 块被跳过。JS/TS 跟随 `tsconfig.json` 的相对 `extends`，字符串和成员调用（`obj.require(...)`）中的伪导入不计入。Java 还识别代码中的全限定类型引用（如 `new com.acme.db.Repo()`）。

项目外的引用作为 `external` 输出，同时给出包名（如 `react`、`@scope/pkg`、`sqlalchemy`）和完整名称，`forbidden` 中两种写法都能匹配。平台相关的 EMB-03 和 CLS-02 只作用于 `arch.yml` 中设置了 `forbidden` 的层。

核心先统一列出项目文件（git 仓库内为已跟踪和未忽略的文件），再按插件的 `files` 模式和 `priority` 把每个文件只分给一个插件。

### Python 脚本目录

从导入文件所在目录开始，遇到含 `__init__.py` 的包就上移一级，直到包外的脚本目录或项目根。例如 `tool/scripts/api/server.py` 在 `api` 包内，导入 `common` 时也会查找 `tool/scripts/common.py`。不同脚本目录的同名模块分别解析，不在整个仓库按文件名猜测。预检与建图使用相同的查找顺序。运行时对 `sys.path` 的任意修改无法静态推断。

### C/C++ 头文件搜索

引号引用优先搜索源文件所在目录。随后按编译数据库的项目内搜索路径、`src` 和项目根目录查找，再检查自动发现的 `include` 目录。多个自动发现的目录同时命中时报告歧义。

根目录或 `build` 下的 `compile_commands.json` 未提供可用的项目内搜索路径时，未命中的引号引用还会尝试匹配项目头文件的完整路径后缀。例如 `"platform/config.hpp"` 可以匹配 `app/platform/config.hpp`，不会匹配 `other/config.hpp`。此步骤跳过隐藏目录、常见构建和依赖目录，排除项目外文件。尖括号引用和显式相对路径不做后缀推断。唯一匹配按项目依赖检查，直接依赖违规会注明路径来自推断，建议对照实际构建配置确认。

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
