"""Selection is independent of outcomes and row multiplicity."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ehlib.sampling import sample


class SamplingTests(unittest.TestCase):
    def test_selection(self):
        rows = [dict(space="S2", case="C1", rev=i, event=e)
                for i, e in enumerate(("owner", "independent", "rework", "overcheck"), 1)]
        rows += [dict(space="S2", case=f"C{i}", rev=1, event="ordinary") for i in range(1, 6)]
        rows.append(dict(space="S2", case="C1", rev=1, event="independent"))
        expected = dict(population=8, ordinary_pool=4, ordinary_selected=1,
                        selected=[dict(space="S2", case="C1", rev=i) for i in range(1, 5)]
                        + [dict(space="S2", case="C2", rev=1)])
        self.assertEqual(sample(dict(seed="batch-1", cases=rows)), expected)
        self.assertEqual(sample(dict(seed="batch-1", cases=rows[::-1] + rows)), expected)
        self.assertEqual(sample(dict(seed="batch-1", cases=rows, ordinary=2))["ordinary_selected"], 2)

    def test_spaces(self):
        row = dict(case="K", rev=1, event="ordinary")
        with self.assertRaises(ValueError):
            sample(dict(seed="s", cases=[row]))
        rows = [dict(row, space="S1", event="owner"), dict(row, space="S2")]
        result = sample(dict(seed="s", cases=rows * 2))
        self.assertEqual(result["ordinary_pool"], 1)
        self.assertEqual(result["selected"], [dict(space=s, case="K", rev=1) for s in ("S1", "S2")])

    def test_small_pools(self):
        self.assertEqual(sample(dict(seed="s", cases=[]))["selected"], [])
        row = dict(space="S2", case="K", rev=1, event="ordinary")
        self.assertEqual(sample(dict(seed="s", cases=[row], ordinary=4))["ordinary_selected"], 1)

    def test_invalid_or_leaking_input(self):
        row = dict(space="S2", case="K", rev=1, event="ordinary")
        base = dict(seed="s", cases=[row])
        for data in [dict(base, seed=""), dict(base, ordinary=False), dict(base, ordinary=0),
                     dict(base, cases=None), dict(base, score=1), dict(cases=[]),
                     *(dict(base, cases=[dict(row, **change)]) for change in (
                         dict(space="bad id"), dict(case="C:/x"), dict(rev=True), dict(event="pass"),
                         dict(event=[]), dict(outcome="changed")))]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                sample(data)


if __name__ == "__main__":
    unittest.main()
