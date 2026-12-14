"""Candidate-state checks must never publish on failure."""
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path

from pyoxigraph import Literal, NamedNode, Store, Triple


class TestCheckedUpdate(unittest.TestCase):
    def exercise(self, store):
        store.update('INSERT DATA { <urn:a> <urn:p> "old" . }')
        before = set(store)
        update = '''
            DELETE DATA { <urn:a> <urn:p> "old" . };
            INSERT DATA {
                <urn:a> <urn:p> "new" .
                <urn:b> <urn:p> "new" .
                GRAPH <urn:history> { <urn:c> <urn:p> "new" . }
            }
        '''
        checks = [
            ('ASK { <urn:a> <urn:p> "old" }', "true"),
            ('ASK { <urn:a> <urn:p> "new" }', None),
            ('SELECT ?v ?missing WHERE { ?s <urn:p> ?v OPTIONAL { ?s <urn:missing> ?missing } } ORDER BY ?s', None),
            ('CONSTRUCT { ?s <urn:p> ?v } WHERE { GRAPH <urn:history> { ?s <urn:p> ?v } }', "nonempty"),
            ('SELECT ?s WHERE { ?s <urn:p> "absent" }', "empty"),
            ('SELECT (COUNT(?s) AS ?count) WHERE { ?s <urn:p> ?v }', None),
        ]
        accepted, results = store.checked_update(update, checks)
        self.assertFalse(accepted)
        self.assertEqual(results[:2], [False, True])
        self.assertEqual(results[2], (["v", "missing"], [[Literal("new"), None], [Literal("new"), None]]))
        self.assertEqual(results[3], [Triple(NamedNode("urn:c"), NamedNode("urn:p"), Literal("new"))])
        self.assertEqual(results[4], (["s"], []))
        self.assertEqual(results[5], (["count"], [[Literal(2)]]))
        self.assertEqual(set(store), before)

        # All queries evaluated even after failure; late error is not a veto.
        for bad, error in [
            ([("ASK {}", "empty")], ValueError),
            ([("ASK {}", "unknown")], ValueError),
            ([("SELECT * WHERE {}", "true")], ValueError),
            ([("not SPARQL", None)], SyntaxError),
        ]:
            with self.assertRaises(error):
                store.checked_update(update, checks + bad)
            self.assertEqual(set(store), before)

        with self.assertRaises(SyntaxError):
            store.checked_update("not update", [])
        self.assertEqual(set(store), before)

        accepted, observed = store.checked_update(update, [("ASK { <urn:a> <urn:p> \"new\" }", "true")] + checks[1:])
        self.assertTrue(accepted)
        self.assertEqual(observed[1:], results[1:])
        self.assertEqual(len(store), 3)
        self.assertTrue(bool(store.query('ASK { GRAPH <urn:history> { <urn:c> <urn:p> "new" } }')))

        # Detached values survive subsequent native writes.
        store.update('DELETE DATA { <urn:a> <urn:p> "new" }')
        self.assertEqual(results[2][1], [[Literal("new"), None], [Literal("new"), None]])

    def test_memory(self):
        self.exercise(Store())

    def test_disk(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "db"
            store = Store(path)
            self.exercise(store)
            store.flush()
            expected = set(store)
            del store
            self.assertEqual(set(Store(path)), expected)

    def test_read_your_writes_and_observe_only(self):
        store = Store()
        accepted, rows = store.checked_update(
            'INSERT DATA { <urn:a> <urn:p> <urn:b> . <urn:b> <urn:p> <urn:c> }',
            [('ASK { <urn:a> <urn:p>+ <urn:c> }', None)],
        )
        self.assertTrue(accepted)
        self.assertEqual(rows, [True])
        self.assertEqual(len(store), 2)


if __name__ == "__main__":
    unittest.main()
