<!-- cleararch:begin -->
## Architecture rules (cleararch)

This project is layered as {layers}. Only outer layers may depend on inner ones.

- Before creating a file or entering an unfamiliar directory, call the MCP tool `arch_context` (CLI: `cleararch context <path>`).
- Before adding an import or include, call `arch_can_depend` (CLI: `cleararch can-depend <file> <target>...`).
- Before finishing a task, call `arch_check` (CLI: `cleararch check --format agent`) and fix every blocking item. Explain warnings in your summary.
- Do not edit `arch.yml` or `.cleararch/baseline.json`. If a rule must be waived, propose the exception to a person.
- The git pre-commit hook runs the same check on staged files.
<!-- cleararch:end -->
