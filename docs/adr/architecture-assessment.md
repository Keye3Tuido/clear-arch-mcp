# ADR: architecture assessment of clear-architecture

Status: maintained by cleararch. Sections 1-3 are regenerated from the code on every check; section 4 holds the decisions agents and people recorded with arch_record_decision.

## 1. Context

52 rules assessed: info 18, n/a 3, pass 19, review 6, warn 6.

## 2. Results

| Rule | Kind | Status | Finding |
|---|---|---|---|
| DEP-01 | auto | pass | dependencies point inward |
| DEP-02 | auto | pass | no dependency cycles |
| DEP-03 | auto | pass | no outward dependency; control flow outward goes through inner interfaces |
| DEP-04 | auto | pass | inner layers do not construct outer types |
| DEP-05 | auto | warn | 24 file reads or writes in inner layers |
| DEP-06 | measure | info | inner layers depend on abstractions or entities |
| DEP-07 | semantic | review | judged per change; see section 4 |
| DEP-08 | auto | pass | public entries are respected |
| DEP-09 | auto | pass | adapters do not depend on frameworks implementations |
| DEP-10 | auto | pass | no framework base classes or annotations inside |
| DEP-11 | semantic | review | judged per change; see section 4 |
| CMP-01 | semantic | review | judged per change; see section 4 |
| CMP-02 | measure | info | 6 of 18 frequently co-changing file pairs cross component boundaries |
| CMP-03 | measure | warn | 1 interfaces have 8 or more methods |
| CMP-04 | measure | warn | release metadata: pyproject.toml |
| CMP-05 | measure | info | 9 components; changes often span components: consider grouping by change (CCP) |
| CMP-06 | semantic | review | judged per change; see section 4 |
| MET-01 | auto | pass | dependencies point at more stable components |
| MET-02 | measure | info | stability and abstractness per component |
| MET-03 | auto | pass | every component has D <= 0.3 |
| MET-04 | measure | warn | D mean 0.35, variance 0.09, outliers: cleararch-domain |
| MET-05 | auto | pass | no changing component in the zone of pain |
| MET-06 | auto | pass | no component in the zone of uselessness |
| MET-07 | measure | info | no saved release metrics yet (saved automatically at tagged commits) |
| CLS-01 | semantic | review | judged per change; see section 4 |
| CLS-02 | auto | pass | no type switches in inner layers |
| CLS-03 | semantic | review | judged per change; see section 4 |
| CLS-04 | measure | warn | 1 module-level or static mutable variables in inner layers |
| STR-01 | measure | info | 1 of 8 component names are technical rather than business terms |
| STR-02 | auto | pass | 0 components declare a public entry; none is bypassed |
| STR-03 | measure | info | no build targets found; boundaries are not enforced by the build |
| STR-04 | auto | pass | every source file belongs to a component |
| BND-01 | measure | info | view and driver files are thin |
| BND-02 | semantic | review | judged per change; see section 4 |
| BND-03 | auto | pass | no SQL text in inner layers (ORM libraries are checked by DEP-05) |
| BND-04 | measure | info | main holds 1 types and 21 branches |
| BND-05 | measure | info | 0 partial boundaries (interface and its only implementations in one component) |
| TST-01 | auto | pass | production code does not depend on tests |
| TST-02 | measure | info | 3 test files exercise inner layers directly, 5 go through outer layers |
| TST-03 | measure | warn | 0 test references to component internals, 2 tests coupled to 8 or more production files |
| TST-04 | auto | pass | no test-support code inside production components |
| TST-05 | measure | info | 0 inner components have no tests; 0 platform ties in inner layers |
| EMB-01 | auto | n/a | no hardware or platform layer detected |
| EMB-02 | auto | n/a | no hardware or platform layer detected |
| EMB-03 | auto | pass | no platform conditionals in inner layers |
| EMB-04 | auto | n/a | no hardware or platform layer detected |
| DEC-01 | measure | info | architecture debt: 0 baselined problems, 0 exceptions |
| DEC-02 | measure | info | external libraries per layer; inner layers use 17 |
| DEC-03 | measure | info | change rate per component (boundaries belong between different rates) |
| DEC-04 | measure | info | 0 interfaces are neither implemented nor used; 0 have one implementation; 4 are used but implemented structurally or not at all |
| DEC-05 | measure | info | 1 deployable units found |
| DEC-06 | measure | info | decoupling mode: source-level (one deployable) |

## 3. Metrics and features for decisions without a single answer

### DEP-03

no outward dependency; control flow outward goes through inner interfaces

```json
{
  "inner_abstractions": 3,
  "inner_abstractions_implemented_outside": 0,
  "outward_dependencies": 0
}
```

### DEP-06

inner layers depend on abstractions or entities

```json
{
  "cross_component_dependencies_from_inner_layers": 21,
  "on_concrete_only": 0
}
```

### CMP-02

6 of 18 frequently co-changing file pairs cross component boundaries

```json
{
  "co_changing_pairs": 18,
  "pairs_across_components": 6,
  "pairs_within_components": 12,
  "window_days": 90
}
```
- README.md + cleararch/__init__.py: 3 commits together (100%)
- README.md + cleararch/core/service.py: 3 commits together (75%)
- README.md + cleararch/domain/version.py: 3 commits together (100%)
- cleararch/__init__.py + pyproject.toml: 3 commits together (100%)
- cleararch/core/service.py + cleararch/templates/global-guidance.md: 3 commits together (100%)
- cleararch/domain/version.py + pyproject.toml: 3 commits together (100%)

### CMP-03

1 interfaces have 8 or more methods

```json
{
  "interfaces": 4,
  "max_methods": 13,
  "wide_interfaces": 1
}
```
- cleararch/core/ports.py:24 Vcs: 13 methods
- To decide: For each wide interface: do all callers use all its methods? Split it per caller if not.

### CMP-04

release metadata: pyproject.toml

```json
{
  "change_log": false,
  "found": [
    "pyproject.toml"
  ],
  "version_file": true
}
```
- To decide: If other projects reuse this code, add a version and a change log.

### CMP-05

9 components; changes often span components: consider grouping by change (CCP)

```json
{
  "co_changes": 18,
  "components": 9,
  "cross_component_co_changes": 14,
  "files_per_component": {
    "cleararch": 4,
    "cleararch-adapters": 3,
    "cleararch-core": 9,
    "cleararch-domain": 9,
    "cleararch-infra": 5,
    "cleararch-integrations": 6,
    "cleararch-plugins": 20,
    "npm-bin": 1,
    "root": 1
  }
}
```

### MET-02

stability and abstractness per component

```json
{
  "cleararch": {
    "A": 0.0,
    "D": 0.25,
    "I": 0.75,
    "layer": "main"
  },
  "cleararch-adapters": {
    "A": 1.0,
    "D": 0.25,
    "I": 0.25,
    "layer": "adapters"
  },
  "cleararch-core": {
    "A": 0.333,
    "D": 0.095,
    "I": 0.571,
    "layer": "usecases"
  },
  "cleararch-domain": {
    "A": 0.0,
    "D": 1.0,
    "I": 0.0,
    "layer": "entities"
  },
  "cleararch-infra": {
    "A": 0.0,
    "D": 0.333,
    "I": 0.667,
    "layer": "frameworks"
  },
  "cleararch-integrations": {
    "A": 0.0,
    "D": 0.2,
    "I": 0.8,
    "layer": "frameworks"
  }
}
```

### MET-04

D mean 0.35, variance 0.09, outliers: cleararch-domain

```json
{
  "mean": 0.355,
  "outliers": [
    "cleararch-domain"
  ],
  "variance": 0.088
}
```

### MET-07

no saved release metrics yet (saved automatically at tagged commits)

```json
{
  "saved": []
}
```

### CLS-04

1 module-level or static mutable variables in inner layers
- cleararch/core/ports.py:66 global _ports
- To decide: Can each be passed in or made immutable? If shared state is needed, keep it in one component.

### STR-01

1 of 8 component names are technical rather than business terms

```json
{
  "component_names": [
    "adapters",
    "bin",
    "cleararch",
    "core",
    "domain",
    "infra",
    "integrations",
    "plugins"
  ],
  "technical": [
    "core"
  ],
  "technical_ratio": 0.12
}
```

### STR-02

0 components declare a public entry; none is bypassed

```json
{
  "components": 9,
  "components_with_public_entry": []
}
```

### STR-03

no build targets found; boundaries are not enforced by the build

```json
{
  "targets": 0
}
```

### BND-01

view and driver files are thin

### BND-04

main holds 1 types and 21 branches

```json
{
  "branches": 21,
  "main_files": 6,
  "types": 1
}
```

### BND-05

0 partial boundaries (interface and its only implementations in one component)

### TST-02

3 test files exercise inner layers directly, 5 go through outer layers

```json
{
  "test_files": 11,
  "test_only_inner_layers": 3,
  "tests_through_outer_layers": 5
}
```
- To decide: Do business-rule tests call use cases directly, without UI, database or framework?

### TST-03

0 test references to component internals, 2 tests coupled to 8 or more production files

```json
{
  "tests_coupled_to_many_files": 2,
  "tests_using_internals": 0
}
```
- tests/test_core.py: depends on 8 production files
- tests/test_autoconfig.py: depends on 10 production files

### TST-05

0 inner components have no tests; 0 platform ties in inner layers

```json
{
  "inner_components": [
    "cleararch-core",
    "cleararch-domain"
  ],
  "platform_ties_in_inner": 0,
  "without_tests": []
}
```

### DEC-01

architecture debt: 0 baselined problems, 0 exceptions

```json
{
  "baseline_debt": 0,
  "exceptions": 0,
  "expired_exceptions": 0
}
```

### DEC-02

external libraries per layer; inner layers use 17

```json
{
  "?": [
    "__future__",
    "asyncio",
    "base64",
    "contextlib",
    "datetime",
    "hashlib",
    "io",
    "json",
    "mcp",
    "os",
    "pathlib",
    "socket",
    "subprocess",
    "sys",
    "tarfile",
    "tempfile",
    "textwrap",
    "threading",
    "unittest",
    "urllib",
    "zipfile"
  ],
  "adapters": [
    "__future__",
    "argparse",
    "json",
    "pathlib",
    "sys",
    "typing"
  ],
  "entities": [
    "__future__",
    "collections",
    "dataclasses",
    "datetime",
    "fnmatch",
    "hashlib",
    "json",
    "pathlib",
    "re",
    "typing"
  ],
  "frameworks": [
    "__future__",
    "_cfamily",
    "_common",
    "_java",
    "_jsfamily",
    "ast",
    "base64",
    "dataclasses",
    "datetime",
    "fnmatch",
    "hashlib",
    "io",
    "json",
    "mcp",
    "os",
    "pathlib",
    "pydantic",
    "re",
    "shlex",
    "shutil",
    "stat",
    "subprocess",
    "sys",
    "tarfile",
    "tempfile",
    "threading",
    "time",
    "tokenize",
    "typing",
    "urllib"
  ],
  "main": [
    "__future__",
    "child_process",
    "json",
    "path",
    "pathlib",
    "sys"
  ],
  "usecases": [
    "__future__",
    "collections",
    "ctypes",
    "dataclasses",
    "datetime",
    "hashlib",
    "json",
    "os",
    "pathlib",
    "re",
    "shutil",
    "socket",
    "tempfile",
    "time",
    "typing",
    "uuid"
  ]
}
```

### DEC-03

change rate per component (boundaries belong between different rates)

```json
{
  "commits_per_component": {
    "cleararch": 5,
    "cleararch-adapters": 4,
    "cleararch-core": 4,
    "cleararch-domain": 5,
    "cleararch-integrations": 4,
    "cleararch-plugins": 2,
    "npm-bin": 1,
    "root": 7
  },
  "window_days": 90
}
```

### DEC-04

0 interfaces are neither implemented nor used; 0 have one implementation; 4 are used but implemented structurally or not at all

```json
{
  "interfaces": 4,
  "unused": 0,
  "used_without_explicit_implementation": 4,
  "with_one_explicit_implementation": 0
}
```

### DEC-05

1 deployable units found

```json
{
  "deployable_units": [
    "."
  ]
}
```

### DEC-06

decoupling mode: source-level (one deployable)

```json
{
  "build_targets": 0,
  "components": 9,
  "decoupling_mode": "source-level (one deployable)"
}
```

## 4. Recorded decisions

- **CMP-03** (2026-12-11, agent): This change only extended integrations/updates.py with PyPI and npm sources; no new interface or module-level state was added, and the wide Vcs port and the global _ports registry are unchanged. Reason: The update sources live in the frameworks layer and talk to the network directly; they are not used by core, so they do not belong in a port.
- **CLS-01** (2026-12-11, agent): Editing core/service.py and core/assess.py was necessary: the test-file allowance belongs in the existing can_depend use case, and review de-duplication belongs where review items are produced; neither is a new variant that a plugin or new implementation could supply. Reason: Both changes adjust existing use-case behaviour (TST-01 semantics and review scoping) rather than adding a new language or adapter.
- **CLS-01** (2026-12-11, agent): Editing core/service.py and core/assess.py was necessary: the test-file allowance belongs in the existing can_depend use case, and review de-duplication belongs where review items are produced. Reason: Both adjust existing use-case behaviour.
