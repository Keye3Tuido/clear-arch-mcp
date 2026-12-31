"""Analysis accepts immutable inputs and still detects high-risk concrete dependencies."""
from __future__ import annotations

import datetime
import unittest
from dataclasses import dataclass
from pathlib import Path

from cleararch.core.config import Component, Config
from cleararch.core.graph import Dep, Graph, Symbol
from cleararch.domain import assessment, changes, metrics, rules
from cleararch.domain.model import Violation


@dataclass(frozen=True)
class Snapshot:
    files: frozenset[str]
    deps: tuple[Dep, ...]
    symbols: tuple[Symbol, ...]
    uses: tuple[()] = ()
    external: tuple[()] = ()
    facts: tuple[()] = ()


class DomainViewsTest(unittest.TestCase):
    def test_committed_activity_and_dirty_files_have_distinct_roles(self) -> None:
        model, view, cli = "orders/model.py", "web/request.py", "cli/main.py"
        bulk = [model, view] + [f"log{i}.txt" for i in range(29)]
        commits = [[model, view, model]] * 3 + [bulk]
        table, findings, history = metrics.measure(
            self.config, self.snapshot, iter(commits), [cli], include_pairs=True)
        self.assertEqual(history.rates, {"orders": 4, "web": 4})
        self.assertEqual(history.volatile, {"orders", "web", "cli"})
        self.assertEqual(history.pairs, [(model, view, 3, 1.0)])
        quick, alerts, activity = metrics.measure(self.config, self.snapshot, commits, [cli])
        self.assertEqual((quick, alerts, activity.rates), (table, findings, history.rates))
        self.assertFalse(activity.pairs)
        self.assertIsNone(metrics.measure(self.config, self.snapshot, None)[2].volatile)
        self.assertEqual(metrics.measure(self.config, self.snapshot, [])[2].volatile, set())

    def setUp(self) -> None:
        self.config = Config(Path("/project"), ["entities", "adapters"], [
            Component("orders", "entities", "orders"),
            Component("web", "adapters", "web"),
            Component("cli", "adapters", "cli"),
        ])
        self.snapshot = Snapshot(
            frozenset({"orders/model.py", "web/request.py", "cli/main.py"}),
            (Dep("web/request.py", "orders/model.py"), Dep("cli/main.py", "orders/model.py")),
            (Symbol("orders/model.py", "Order"), Symbol("web/request.py", "Request"),
             Symbol("cli/main.py", "Command")),
        )

    def test_metrics_still_report_a_concrete_changing_dependency(self) -> None:
        graph = self.snapshot
        table = metrics.compute(self.config, graph)
        summary = metrics.summary(table)
        self.assertEqual(table["orders"].distance, 1.0)
        self.assertEqual(summary["outliers"], ["orders"])
        findings = metrics.violations(self.config, graph, table, volatile={"orders"})
        data = assessment.Inputs(self.config, graph, findings, table, summary)
        statuses = {r["id"]: r["status"] for r in assessment.assess(data)}
        for rule in ("MET-03", "MET-04", "MET-05"):
            self.assertEqual(statuses[rule], "warn", rule)

    def test_only_reported_production_pairs_participate_in_reviews(self) -> None:
        graph = self.snapshot
        table = metrics.compute(self.config, graph)
        order, web, cli = "orders/model.py", "web/request.py", "cli/main.py"
        pairs = [(order, web, 4, 1.0), (web, cli, 3, 0.75)]
        data = assessment.Inputs(self.config, graph, [], table, metrics.summary(table),
                                 co_change=[*pairs, (order, "removed.py", 5, 1.0)],
                                 change_rate={"orders": 4, "web": 2, "cli": 1})
        result = assessment.evaluate(data)
        self.assertEqual(result.coupling.cross, pairs)
        self.assertEqual(result.evidence["CMP-02"].pairs, tuple(pairs))
        self.assertEqual(result.evidence["DEC-03"].pairs, (pairs[0],))
        self.assertEqual(result.evidence["DEC-03"].components, {"orders"})
        self.assertEqual(result.evidence["DEC-03"].files, {order, web})
        cmp05 = next(r for r in result.rules if r["id"] == "CMP-05")
        self.assertEqual(cmp05["metrics"]["cross_component_co_changes"], len(pairs))

    def test_frozen_and_assembled_graphs_produce_the_same_results(self) -> None:
        snapshot = self.snapshot
        graph = Graph(files=set(snapshot.files), deps=list(snapshot.deps), symbols=list(snapshot.symbols))
        table = metrics.compute(self.config, snapshot)
        self.assertEqual(metrics.compute(self.config, graph), table)
        summary = metrics.summary(table)
        frozen = assessment.Inputs(self.config, snapshot, [], table, summary, test_graph=snapshot)
        assembled = assessment.Inputs(self.config, graph, [], table, summary, test_graph=graph)
        self.assertEqual(assessment.assess(frozen), assessment.assess(assembled))

    def test_policy_views_do_not_require_unrelated_project_settings(self):
        class Owners:
            component_of = self.config.component_of
            is_test = self.config.is_test
            is_ignored = self.config.is_ignored

        class Layers(Owners):
            components = self.config.components
            ranked = self.config.ranked
            layer_rank = self.config.layer_rank

        class Overrides:
            severity = {"DEP-01": "warning"}
            confirmed = True
            exception_for = self.config.exception_for

        class Trend:
            d_jump = 0.1

        self.assertEqual(set(changes.production_components(Owners(), self.snapshot)), self.snapshot.files)
        src, dst = "orders/model.py", "web/request.py"
        rule, message, fix = rules.dependency_violation(Layers(), src, dst)
        issue = Violation(rule, src, 1, dst, message, fix)
        reviewed = rules.finalize(Overrides(), [issue], datetime.date(2026, 1, 1))
        self.assertEqual((reviewed[0].rule, reviewed[0].severity), ("DEP-01", "warning"))
        table = metrics.compute(self.config, self.snapshot)
        delta = metrics.compare(Trend(), table, {"orders": 0.0}, "previous")
        self.assertEqual([row["component"] for row in delta], ["orders"])

    def test_rule_check_only_needs_file_references(self) -> None:
        @dataclass(frozen=True)
        class References:
            files: frozenset[str]
            deps: tuple[Dep, ...]
            uses: tuple[()] = ()
            external: tuple[()] = ()

        refs = References(self.snapshot.files, (Dep("orders/model.py", "web/request.py"),))
        problems = rules.evaluate(self.config, refs, cycles=True)
        self.assertEqual([p.rule for p in problems], ["DEP-01"])
