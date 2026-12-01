import importlib.util
import os
import unittest

from tests import make_web_fixture

spec = importlib.util.spec_from_file_location("d1io", os.path.join(make_web_fixture.ROOT, "crawler", "src", "d1io.py"))
d1io = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d1io)

NULL = object()


class D1IOTest(unittest.TestCase):
    def test_to_d1_maps_none_and_bools(self):
        self.assertEqual([d1io.to_d1(v, NULL) for v in (None, True, False, 3, 1.5, "x")], [NULL, 1, 0, 3, 1.5, "x"])

    def test_batches_split_statements(self):
        stmts = [("S", (k,)) for k in range(120)]
        self.assertEqual([len(b) for b in d1io.batches(stmts, 50)], [50, 50, 20])
        self.assertEqual(list(d1io.batches([], 50)), [])

    def test_seeds_from_the_secret(self):
        self.assertEqual(d1io.seeds(" 11, 22 ,,"), ["11", "22"])
        self.assertEqual(d1io.seeds(None), [])


if __name__ == "__main__":
    unittest.main()
