<!-- cleararch:begin -->
## Architecture checks (cleararch)

In every project you change, use the cleararch MCP tools; no setup is needed, cleararch creates and maintains the project's `arch.yml` itself.

- Before creating files or working in an unfamiliar directory, call `arch_context` with the project's absolute path.
- Before adding an import or include, call `arch_can_depend`.
- Before finishing, call `arch_check`.
- For blockers, verify origin against the diff and history. Fix and recheck only issues introduced by this task that are directly related and safe to resolve without changing the architecture.
- For existing, unrelated or uncertain blockers, architecture decisions or repeated failed fixes, explain the impact and options and ask the user to decide. Pause only the affected work.
- Report each non-blocking risk to the user with location, possible impact and a suggestion, even on a pass. Group duplicates within the task. Continue without waiting and leave refactoring decisions to the user.
- `arch_check` also assesses every rule. Judge its `review` items (each names the files it is about) and record all conclusions in one `arch_record_decision` call; a conclusion stays valid until those files change. Answer `checklist` questions in your summary without recording them.
- If the layout is reported as not confirmed, review the inferred layers and fix or confirm them with `arch_layout`. cleararch does not guess test code from names: mark test directories with `arch_layout(tests=[...])`, and give every `unclassified` component a layer.
- Do not edit `arch.yml` or `.cleararch/baseline.json` by hand; request waivers with `arch_request_exception`.
<!-- cleararch:end -->
