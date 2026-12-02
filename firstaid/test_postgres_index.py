from unittest import skipUnless

import numpy as np
from django.db import connection
from django.test import TransactionTestCase

from .postgres_index import nearest, publish


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL with pgvector")
class PostgresIndexTests(TransactionTestCase):
    def test_best_piece_per_distinct_parent_and_rebuild(self):
        x, y, z = np.eye(3, 384, dtype=np.float32)
        docs = [{"doc": name} for name in ("first", "second", "third")]
        publish([x, x, y, z], [0, 0, 1, 2], docs)
        hits = nearest(x, 2)
        self.assertEqual([h["doc"] for h in hits], ["first", "second"])
        self.assertAlmostEqual(hits[0]["score"], 1.0)
        with self.assertRaises(ValueError):
            publish([x], [], docs)
        self.assertEqual(nearest(x, 1), hits[:1])
        publish([y], [0], [{"doc": "replacement"}])
        self.assertEqual(nearest(y, 3), [{"doc": "replacement", "score": 1.0}])
