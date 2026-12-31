<!-- cleararch:begin -->
## Architecture checks (cleararch)

In every project you change, use the cleararch MCP tools; no setup is needed, cleararch creates and maintains the project's `arch.yml` itself.

- For every source edit, including tests, scripts, offline tasks and directories without Git, run local `arch_context` before editing and `arch_check` after editing. These analyze local files without calling the application or its live services. Reading arch.yml or running tests alone does not perform these checks. Respect explicit user opt-outs.
- Before creating files or working in an unfamiliar directory, call `arch_context` with the project's absolute path.
- Before adding an import or include, call `arch_can_depend`.
- Treat documents as project constraints. For ordinary requirement and code changes, inspect `architecture.documents.maintenance` and `impact`, read both sides, and maintain directly affected implementation and documentation together by default. Respect narrower instructions. No separate prompt or routine approval is needed. Verify authority before editing. Preserve facts, attribution, conditions, exceptions, reading order, links, assets and unknown content. Preview structural edits with `arch_organize`, record only verified `doc_relations` and recheck affected paths. Keep unrelated material intact. Ask only when a consequential choice remains unresolved.
- Before finishing, call `arch_check`.
- Run the final check after the last code or layout edit, for every modified repository including submodules. For each checkout, include a short architecture paragraph in the final reply using `arch_check.user_report`. Preserve the exact checked/recognized counts, project blockers, baseline and outside-baseline counts, main rule IDs, unverified boundary count, cycle groups, single-layer gaps and any analysis limitations. Translate for the user. A scoped pass alone does not establish project health.
- Leave newly created `arch.yml` and `.cleararch/` (especially baseline.json and state.json) in place even on a minimal edit. Never delete or revert them as cleanup. They are persistent project records. Only an explicit user or project opt-out overrides this default. Do not stage or commit without authorization.
- When a language has no available adapter, explicitly ask the user in the final reply whether to create one. Group languages in one question, include counts and example paths, and do not create or install adapters without consent. Continue the task and all supported checks without waiting. No reply means no adapter.
- For blockers, verify origin against the diff and history. Fix and recheck only issues introduced by this task that are directly related and safe to resolve without changing the architecture.
- For existing, unrelated or uncertain blockers, architecture decisions or repeated failed fixes, explain the impact and options and ask the user to decide. Pause only the affected work.
- Report each non-blocking risk to the user with location, possible impact and a suggestion, even on a pass. Group duplicates within the task. Continue without waiting and leave refactoring decisions to the user.
- `arch_check` also assesses every rule. Judge its `review` items (each names the files it is about) and record all conclusions in one `arch_record_decision` call; a conclusion stays valid until those files change. Answer `checklist` questions in your summary without recording them.
- By default, track `arch.yml` and `.cleararch/` in Git, including archives, unless project policy says otherwise. Exclude `.cleararch/arch.lock`.
- Do not edit `arch.yml` or `.cleararch/baseline.json` by hand; request waivers with `arch_request_exception`.
- Review `layout_evidence` with source roles and imports before changing layers. Classify each component once. Do not guess layers or flatten them to clear findings. Leave uncertain roles pending and continue the task. Mark verified tests via `arch_layout(tests=[...])`.
<!-- cleararch:end -->
