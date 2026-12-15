from __future__ import annotations

import gc
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from pyoxigraph import (
    Literal,
    NamedNode,
    QueryBoolean,
    QuerySolutions,
    QueryTriples,
    Store,
    Triple,
    Variable,
)


class TestCheckedUpdate(unittest.TestCase):
    def exercise(self, store: Store) -> None:
        store.update('INSERT DATA { <urn:a> <urn:p> "old" }')
        before = set(store)
        update = """
            DELETE DATA { <urn:a> <urn:p> "old" };
            INSERT DATA {
                <urn:a> <urn:p> "new" .
                <urn:b> <urn:p> "new" .
                GRAPH <urn:history> { <urn:c> <urn:p> "new" }
            }
        """
        checks: list[tuple[str, str | None]] = [
            ('ASK { <urn:a> <urn:p> "old" }', "true"),
            ('ASK { <urn:a> <urn:p> "new" }', None),
            (
                "SELECT ?v ?missing WHERE { ?s <urn:p> ?v "
                "OPTIONAL { ?s <urn:missing> ?missing } } ORDER BY ?s",
                None,
            ),
            (
                "CONSTRUCT { ?s <urn:p> ?v } WHERE { "
                "GRAPH <urn:history> { ?s <urn:p> ?v } }",
                "nonempty",
            ),
            ('SELECT ?s WHERE { ?s <urn:p> "absent" }', "empty"),
        ]
        accepted, results = store.checked_update(update, checks)
        self.assertFalse(accepted)
        self.assertEqual(set(store), before)
        self.assertIsInstance(results[0], QueryBoolean)
        self.assertFalse(results[0])
        self.assertTrue(results[1])
        solutions = results[2]
        assert isinstance(solutions, QuerySolutions)
        self.assertEqual(solutions.variables, [Variable("v"), Variable("missing")])
        self.assertEqual(
            [(row["v"], row["missing"]) for row in solutions],
            [(Literal("new"), None), (Literal("new"), None)],
        )
        triples = results[3]
        assert isinstance(triples, QueryTriples)
        self.assertEqual(
            list(triples),
            [Triple(NamedNode("urn:c"), NamedNode("urn:p"), Literal("new"))],
        )
        empty = results[4]
        assert isinstance(empty, QuerySolutions)
        self.assertEqual(list(empty), [])

        for bad in [("ASK {}", "empty"), ("ASK {}", "unknown"), ("SELECT * WHERE {}", "true")]:
            with self.assertRaises(ValueError):
                store.checked_update(update, [*checks, bad])
            self.assertEqual(set(store), before)
        with self.assertRaises(SyntaxError):
            store.checked_update(update, [*checks, ("not SPARQL", None)])
        with self.assertRaises(SyntaxError):
            store.checked_update("not update", [])
        with self.assertRaises(ValueError):
            store.checked_update(update, checks, max_results=2)
        self.assertEqual(set(store), before)

        accepted, observed = store.checked_update(
            update, [('ASK { <urn:a> <urn:p> "new" }', "true"), *checks[1:]], max_results=3
        )
        self.assertTrue(accepted)
        self.assertEqual(len(store), 3)
        self.assertTrue(store.query('ASK { GRAPH <urn:history> { <urn:c> <urn:p> "new" } }'))

        store.update('DELETE DATA { <urn:a> <urn:p> "new" }')
        rows = observed[2]
        assert isinstance(rows, QuerySolutions)
        self.assertEqual([row["v"] for row in rows], [Literal("new"), Literal("new")])

    def test_memory(self) -> None:
        self.exercise(Store())

    @unittest.skipIf(sys.platform == "emscripten", "No disk store on WebAssembly")
    def test_disk(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "db"
            store = Store(path)
            self.exercise(store)
            store.flush()
            expected = set(store)
            del store
            gc.collect()
            self.assertEqual(set(Store(path)), expected)

    def test_empty_checks_and_observe_only(self) -> None:
        store = Store()
        update = "INSERT DATA { <urn:a> <urn:p> <urn:b> . <urn:b> <urn:p> <urn:c> }"
        accepted, results = store.checked_update(update, [])
        self.assertTrue(accepted)
        self.assertEqual(results, [])
        accepted, results = store.checked_update(
            "INSERT DATA {}", [("ASK { <urn:a> <urn:p>+ <urn:c> }", None)], max_results=0
        )
        self.assertTrue(accepted)
        self.assertTrue(results[0])
        self.assertEqual(len(store), 2)

    def test_detached_results_after_store_destruction(self) -> None:
        store = Store()
        accepted, results = store.checked_update(
            "INSERT DATA { <urn:a> <urn:p> <urn:b> }",
            [
                ("SELECT ?s WHERE { ?s <urn:p> ?o }", None),
                ("DESCRIBE <urn:a>", None),
            ],
        )
        self.assertTrue(accepted)
        del store
        gc.collect()
        solutions, triples = results
        assert isinstance(solutions, QuerySolutions)
        assert isinstance(triples, QueryTriples)
        self.assertEqual([row["s"] for row in solutions], [NamedNode("urn:a")])
        self.assertEqual(
            list(triples),
            [Triple(NamedNode("urn:a"), NamedNode("urn:p"), NamedNode("urn:b"))],
        )

    def test_named_graph_rollback_and_late_update_error(self) -> None:
        store = Store()
        store.update("CREATE GRAPH <urn:existing>")
        accepted, _ = store.checked_update(
            "DROP GRAPH <urn:existing>; CREATE GRAPH <urn:new>",
            [("ASK { FILTER(false) }", "true")],
        )
        self.assertFalse(accepted)
        self.assertEqual(list(store.named_graphs()), [NamedNode("urn:existing")])
        with self.assertRaises(RuntimeError):
            store.checked_update("CREATE GRAPH <urn:new>; CREATE GRAPH <urn:existing>", [])
        self.assertEqual(list(store.named_graphs()), [NamedNode("urn:existing")])

    def test_result_budget(self) -> None:
        store = Store()
        update = "INSERT DATA { <urn:a> <urn:p> <urn:b> }"
        checks: list[tuple[str, str | None]] = [
            ("SELECT * WHERE { ?s ?p ?o }", "nonempty"),
            ("CONSTRUCT WHERE { ?s ?p ?o }", None),
        ]
        with self.assertRaises(ValueError):
            store.checked_update(update, checks, max_results=1)
        self.assertEqual(len(store), 0)
        accepted, _ = store.checked_update(update, checks, max_results=2)
        self.assertTrue(accepted)
        self.assertEqual(len(store), 1)
