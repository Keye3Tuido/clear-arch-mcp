<!-- cleararch:begin -->
## Architecture checks (cleararch)

In every project you change, use the cleararch MCP tools; no setup is needed, cleararch creates and maintains the project's `arch.yml` itself.

- Before creating files or working in an unfamiliar directory, call `arch_context` with the project's absolute path.
- Before adding an import or include, call `arch_can_depend`.
- Before finishing, call `arch_check`; fix every blocking item and explain warnings in your summary.
- `arch_check` also assesses every rule. For each `review` item it returns, judge the question and record your conclusion with `arch_record_decision`; it is collected in the project's ADR.
- If the layout is reported as not confirmed, review the inferred layers and fix or confirm them with `arch_layout`.
- Do not edit `arch.yml` or `.cleararch/baseline.json` by hand; request waivers with `arch_request_exception`.
<!-- cleararch:end -->
