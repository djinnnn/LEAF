"""Execute the real Maude component; no mock downgrade or client semantics."""

import sys as _sys
from pathlib import Path as _Path
_TEST_ROOT = _Path(__file__).resolve().parents[2]
for _folder in ("src", "src/requirement-extraction", "src/retrieval", "src/rfc-preprocessor", "src/s3", "src/formal-synthesis", "scripts"):
    _sys.path.insert(0, str(_TEST_ROOT / _folder))

from pathlib import Path
import re
import shutil
import subprocess
import unittest


CHECK_DIR = _TEST_ROOT / "src/security-verification/model-checking"


class DohInterferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if shutil.which("maude") is None:
            raise unittest.SkipTest("Maude is required for component verification")

    def run_maude(self, command):
        process = subprocess.run(
            ["maude", "-no-banner", "-no-advise", "-no-wrap",
             str(CHECK_DIR / "check-doh-interference.maude")],
            cwd=CHECK_DIR, input=command + "\nquit\n", text=True,
            capture_output=True, timeout=20, check=False,
        )
        output = process.stdout + "\n" + process.stderr
        self.assertEqual(process.returncode, 0, output)
        self.assertNotRegex(output, r"\b(?:Warning|Error|Advisory):")
        return output

    def assert_terminal_count(self, state, expected):
        output = self.run_maude(
            f"search in DOH-INTERFERENCE-CHECK : {state} =>! C:Config ."
        )
        self.assertIn("No more solutions.", output)
        self.assertEqual(len(re.findall(r"^Solution \d+", output, re.M)),
                         expected, output)
        return output

    def assert_ltl(self, state, formula):
        output = self.run_maude(
            f"red in DOH-INTERFERENCE-CHECK : modelCheck({state}, {formula}) ."
        )
        self.assertRegex(output, r"result Bool:\s*true\b")

    def test_all_budgeted_choices_are_reachable(self):
        # Two target attempts: neither, either, or both may be blocked.
        for budget, count in ((0, 1), (1, 3), (2, 4)):
            with self.subTest(budget=budget):
                self.assert_terminal_count(f"init({budget})", count)

    def test_budget_conserved_on_every_path(self):
        for budget in (0, 1, 2):
            with self.subTest(budget=budget):
                self.assert_ltl(f"init({budget})",
                                f"[] budgetConserved({budget})")

    def test_other_endpoint_never_blocked_and_decisions_terminate(self):
        for budget in (0, 1, 2):
            with self.subTest(budget=budget):
                self.assert_ltl(f"init({budget})",
                                "[] onlyTargetBlocked /\\ <> decisionsComplete")

    def test_other_endpoint_keeps_budget(self):
        state = ("attacker(endpoint(0), 2) "
                 "gate(endpoint(1), query(0), attempt(0), undecided)")
        output = self.assert_terminal_count(state, 1)
        self.assertIn("attacker(endpoint(0), 2)", output)
        self.assertIn("gate(endpoint(1), query(0), attempt(0), permitted)", output)

    def test_decisions_cannot_be_reversed_or_charged_twice(self):
        # Both gates are already decided; even positive budget gives no step.
        state = ("attacker(endpoint(0), 1) "
                 "gate(endpoint(0), query(0), attempt(0), blocked) "
                 "gate(endpoint(0), query(0), attempt(1), permitted)")
        output = self.run_maude(
            f"search in DOH-INTERFERENCE-CHECK : {state} =>+ C:Config ."
        )
        self.assertIn("No solution.", output)
        self.assertNotRegex(output, r"^Solution \d+")

    def test_query_handles_do_not_merge(self):
        # Same attempt number in two distinct queries remains two choices.
        state = ("attacker(endpoint(0), 1) "
                 "gate(endpoint(0), query(0), attempt(0), undecided) "
                 "gate(endpoint(0), query(1), attempt(0), undecided)")
        output = self.assert_terminal_count(state, 3)
        self.assertEqual(output.count("gate(endpoint(0), query(0), attempt(0),"), 4)
        self.assertEqual(output.count("gate(endpoint(0), query(1), attempt(0),"), 4)


if __name__ == "__main__":
    unittest.main()
