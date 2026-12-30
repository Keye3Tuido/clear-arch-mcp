<!-- cleararch:begin -->
## Architecture rules (cleararch)

This project is layered as {layers}. Only outer layers may depend on inner ones.

- Before creating a file or entering an unfamiliar directory, call the MCP tool `arch_context` (CLI: `cleararch context <path>`).
- Before adding an import or include, call `arch_can_depend` (CLI: `cleararch can-depend <file> <target>...`).
- Before finishing a task, call `arch_check` (CLI: `cleararch check --format agent`).
- For blockers, verify origin against the diff and history. Fix and recheck only issues introduced by this task that are directly related and safe to resolve without changing the architecture.
- For existing, unrelated or uncertain blockers, architecture decisions or repeated failed fixes, explain the impact and options and ask the user to decide. Pause only the affected work.
- Report each non-blocking risk to the user with location, possible impact and a suggestion, even on a pass. Group duplicates within the task. Continue without waiting and leave refactoring decisions to the user.
- Do not edit `arch.yml` or `.cleararch/baseline.json`. If a rule must be waived, propose the exception to a person.
- The git pre-commit hook runs the same check on staged files.
<!-- cleararch:end -->
