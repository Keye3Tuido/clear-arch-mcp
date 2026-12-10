<!-- archcheck:begin -->
## Architecture rules (archcheck)

This project is layered as {layers}. Only outer layers may depend on inner ones.

- Before creating a file or entering an unfamiliar directory, call the MCP tool `arch_context` (CLI: `archcheck context <path>`).
- Before adding an import or include, call `arch_can_depend` (CLI: `archcheck can-depend <file> <target>...`).
- Before finishing a task, call `arch_check` (CLI: `archcheck check --format agent`) and fix every blocking item. Explain warnings in your summary.
- Do not edit `arch.yml` or `.archcheck/baseline.json`. If a rule must be waived, propose the exception to a person.
- The git pre-commit hook runs the same check on staged files.
<!-- archcheck:end -->
