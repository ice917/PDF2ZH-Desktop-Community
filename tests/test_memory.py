r"""Offline regressions. From this repository use runtime\python.exe -B tests/test_memory.py."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "core/tools"))
import domain_terms as dt
import translation_memory as tm


class MemoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        for name, folder in [('P2Z_PROJ', self.base), ('P2Z_TM_DIR', self.base/'cache'), ('P2Z_REFRESH', '0')]:
            self.addCleanup(self.restore, name, os.environ.get(name))
            os.environ[name] = str(folder)
        (self.base/'source.sha').write_text("same paper", "utf8")
        self.cfg = dict(provider="test", model="example", base="local")
        self.src = {1: "Overview", 2: "A robotic fish.", 3: "References"}

    @staticmethod
    def restore(name, old):
        if old is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = old

    def memory(self, target="仿生机器鱼", domain=dt.WATER):
        plan = dt.plan([dt.make("robotic fish", target, domain, strict=True)], domain, self.src, {3})
        return tm.Memory(self.cfg, list(self.src.items()), {}, "", plan)

    def test_cache(self):
        m = self.memory()
        self.assertEqual(m.reuse(), {})
        self.assertEqual(set(m.keys), {1, 2})
        draft = {1: "概述", 2: "仿生机器鱼"}
        tm.promote(draft)
        self.assertEqual(self.memory().reuse(), draft)
        self.assertEqual(self.memory("机器鱼").reuse(), {1: "概述"})
        self.assertEqual(self.memory(domain=dt.ALL).reuse(), {})
        self.cfg["model"] = "another"
        self.assertEqual(self.memory().reuse(), {})
        self.cfg["model"] = "example"
        os.environ["P2Z_REFRESH"] = "1"
        self.assertEqual(self.memory().reuse(), {})
        os.environ["P2Z_REFRESH"] = "0"
        key = m.keys[1]
        tm.write(m.root/key[:2]/(key+".json"), dict(text="invalid", key=key))
        self.assertEqual(self.memory().reuse(), {2: draft[2]})

    def test_read_only_context(self):
        src = {1: "The authors found that the plant had three successful",
               2: "gametes in this example.", 3: "Locked material"}
        for k in (1, 2):
            hint = tm.hints([(k, src[k])], src, {3})
            self.assertIn("S1 与 S2", hint)
            self.assertIn(src[3-k], hint)
            self.assertNotIn(src[3], hint)
        _, notes = tm.seam_checks(src, {1: "三个可育配子", 2: "配子有"})
        self.assertIn("重复「配子」", str(notes))

    def test_seams(self):
        for invalid in ("5 人⋮另有 2 人", "⋮2 人及 5 人"):
            errors, _ = tm.seam_checks({1: "2 persons⋮and 5 persons"}, {1: invalid})
            self.assertTrue(errors)
        errors, notes = tm.seam_checks({1: "There was no evidence."}, {1: "存在证据。"})
        self.assertFalse(errors)
        self.assertTrue(notes)

    def test_usage(self):
        for usage in ({}, {"input_tokens": 100}, {"prompt_cache_hit_tokens": 101, "prompt_tokens": 100}):
            self.assertIsNone(tm.usage_row(usage, True)["cached"])
        self.assertEqual(tm.usage_row({"input_tokens": 100, "input_tokens_details": {"cached_tokens": 0}}, True)["cached"], 0)


if __name__ == "__main__":
    unittest.main()
