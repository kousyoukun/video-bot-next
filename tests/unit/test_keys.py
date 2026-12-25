import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from vdl.core.keys import Keys  # noqa: E402


class KeysTest(unittest.TestCase):
    def test_prefix_normalisation(self):
        self.assertEqual(Keys("vdl").prefix, "vdl:")
        self.assertEqual(Keys("vdl:").prefix, "vdl:")

    def test_key_layout(self):
        k = Keys("vdl:")
        self.assertEqual(k.leader, "vdl:leader")
        self.assertEqual(k.leader_term, "vdl:leader:term")
        self.assertEqual(k.task("abc12345"), "vdl:task:abc12345")
        self.assertEqual(k.task_lease("abc12345"), "vdl:task:abc12345:lease")
        self.assertEqual(k.task_cancel("abc12345"), "vdl:task:abc12345:cancel")
        self.assertEqual(k.batch_children("abc12345"), "vdl:batch:abc12345:children")
        self.assertEqual(k.cookies("youtube"), "vdl:cookies:youtube")
        self.assertEqual(k.settings, "vdl:settings")
        self.assertEqual(k.history, "vdl:history")
        self.assertEqual(k.node_hb("n1"), "vdl:node:n1:hb")


if __name__ == "__main__":
    unittest.main()
