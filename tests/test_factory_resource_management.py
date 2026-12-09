"""Real SQLite tests for rolling admission limits, including concurrent writers."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from factory_resource_management import ResourceLimits, WINDOW, usage, reserve, autonomous_children


class FactoryResourceTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"budget.sqlite"
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("""CREATE TABLE factory_resource_turns (
                id INTEGER PRIMARY KEY,repo TEXT NOT NULL,lane TEXT NOT NULL,
                reserved_at INTEGER NOT NULL)""")

    def claim(self,repo,now,limits):
        with closing(sqlite3.connect(self.path,timeout=5)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            return reserve(db,repo,"developer",now,limits)

    def test_rolling_repository_and_profile_limits(self):
        limits=ResourceLimits(3,2,1)
        self.assertTrue(self.claim("a/r",100,limits))
        self.assertTrue(self.claim("a/r",101,limits))
        self.assertFalse(self.claim("a/r",102,limits))
        self.assertTrue(self.claim("b/r",102,limits))
        self.assertFalse(self.claim("c/r",103,limits))
        # A backwards clock does not make existing reservations free.
        self.assertFalse(self.claim("c/r",99,limits))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(usage(db,"a/r",103)["repository_used"],2)
            self.assertEqual(usage(db,"b/r",103)["global_used"],3)
        self.assertTrue(self.claim("c/r",100+WINDOW,limits))
        self.assertFalse(self.claim("b/r",100+WINDOW,limits))

    def test_concurrent_reservations_never_exceed_cap(self):
        limits=ResourceLimits(5,3,2)
        with ThreadPoolExecutor(max_workers=8) as pool:
            answers=list(pool.map(lambda _:self.claim("a/r",100,limits),range(16)))
        self.assertEqual(sum(answers),3)
        with ThreadPoolExecutor(max_workers=8) as pool:
            answers=list(pool.map(lambda _:self.claim("b/r",100,limits),range(16)))
        self.assertEqual(sum(answers),2)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(usage(db,"b/r",100)["global_used"],5)

    def test_limits_validation_and_child_allocation(self):
        for args in [(True,1,1),(1,2,1),(0,0,0),(48,16,9),(48,16,True)]:
            with self.assertRaises(ValueError):
                ResourceLimits(*args)
        clients={"developer-3":3,"developer-1":1,"developer-2":2}
        self.assertEqual(autonomous_children(clients,ResourceLimits(4,3,2)),
                         {"developer-1":1,"developer-2":2})
        self.assertEqual(autonomous_children(clients,ResourceLimits(4,3,0)),{})
        self.assertEqual(len(clients),3)
        self.assertFalse(ResourceLimits(3,3,1).allows(dict(global_used=2,repository_used=0),2))
