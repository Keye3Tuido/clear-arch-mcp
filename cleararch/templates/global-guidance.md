<!-- cleararch:begin -->
## Architecture checks (cleararch)

In every project you change, use the cleararch MCP tools; no setup is needed, cleararch creates and maintains the project's `arch.yml` itself.

- Before creating files or working in an unfamiliar directory, call `arch_context` with the project's absolute path.
- Before adding an import or include, call `arch_can_depend`.
- Before finishing, call `arch_check`; fix every blocking item and explain warnings in your summary.
- `arch_check` also assesses every rule. Judge its `review` items (each names the files it is about) and record all conclusions in one `arch_record_decision` call; a conclusion stays valid until those files change. Answer `checklist` questions in your summary without recording them.
- If the layout is reported as not confirmed, review the inferred layers and fix or confirm them with `arch_layout`. cleararch does not guess test code from names: mark test directories with `arch_layout(tests=[...])`, and give every `unclassified` component a layer.
- Do not edit `arch.yml` or `.cleararch/baseline.json` by hand; request waivers with `arch_request_exception`.
<!-- cleararch:end -->
