# ClearArch 自身开发

本仓库日常开发启用 ClearArch 和 Lucid Workflow。开发会话开始时，若服务可用，用项目绝对路径调用 workflow.bootstrap_readonly 核对任务并登记工作，完成后记录验证。本仓优先使用工作区的 ClearArch。修改源码前主动调用 arch_context，新增依赖前用 arch_can_depend，完成后用 arch_check。确认架构时用源码和入口核实归属、依赖和测试边界，使用 arch_layout 登记，勿手改配置或基线。优先复用脚本和增量检查，人工或 AI 复核未确定的边界及设计判断。

自检前用 `python -m cleararch --version` 核对工作区版本。宿主版本不同或无法核实时，直接使用本仓 `python -m cleararch mcp`，或在根目录使用 `python -m cleararch context`、`can-depend`、`check` 等价检查，避免旧版重写布局。收尾运行 `python -m cleararch check --scope full --include deps,cycles,metrics --require-standard` 刷新评估。核对 scripts 下两个打包入口属于 main，若旧版重新加入 scripts/** 过滤，用本仓 arch_layout 将 scripts 设为 main。测试异常场景使用隔离项目。以上均为开发辅助，服务不可用时可用本地测试和源码复核。安装、打包、CI 和发布不要求接入任一服务，无需配置账号、额外安装或改动发布环境。

本仓库的 `.cleararch/` 只保留在本地，不纳入 Git。接入 ClearArch 的其他项目默认将 `arch.yml` 和 `.cleararch/`（含归档，排除运行锁 `arch.lock`）随代码提交。项目另有约定时，遵循该项目的约定。

本仓库的 `arch.yml` 和 `docs/adr/architecture-assessment.md` 继续由 Git 跟踪，仅供开发使用。以上自检文件均不随源码归档或安装包分发。

获得提交授权后，按独立改动组织提交。功能与对应测试放在一起，发版时将版本号变更和发布说明单独提交。保留同一功能必需的跨组件修改，让共同变更记录反映真实的维护关系。
