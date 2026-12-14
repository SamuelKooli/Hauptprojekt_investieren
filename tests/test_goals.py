"""Check legacy portfolio upgrades and explicit investment-goal changes."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from portfolio import PortfolioError, list_positions, update_goal


class GoalTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "legacy.sqlite3"
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute(
                "CREATE TABLE positions (symbol TEXT PRIMARY KEY, name TEXT NOT NULL, exchange TEXT NOT NULL, "
                "quantity TEXT NOT NULL, average_price TEXT NOT NULL, currency TEXT NOT NULL, created_at INTEGER NOT NULL)"
            )
            connection.execute("INSERT INTO positions VALUES (?, ?, ?, ?, ?, ?, ?)",
                               ("AAPL", "Apple", "NASDAQ", "1.25", "100.50", "CHF", 123))

    def test_legacy_upgrade_keeps_purchase_data_and_is_repeatable(self):
        original = list_positions(self.database)[0]
        self.assertEqual(original["investmentGoal"], "")
        self.assertEqual(original["goalVersion"], 0)
        self.assertEqual(original["costBasis"], "125.625")
        self.assertEqual(original["currency"], "CHF")
        self.assertEqual(original["createdAt"], 123)
        self.assertEqual(list_positions(self.database)[0], original)

    def test_only_a_changed_saved_goal_increments_version(self):
        first = update_goal("AAPL", "  Hold for three years.  ", self.database)
        self.assertEqual(first["investmentGoal"], "Hold for three years.")
        self.assertEqual(first["goalVersion"], 1)
        self.assertEqual(update_goal("AAPL", "Hold for three years.", self.database), first)
        cleared = update_goal("AAPL", "", self.database)
        self.assertEqual(cleared["goalVersion"], 2)
        self.assertEqual(cleared["investmentGoal"], "")
        self.assertEqual(cleared["costBasis"], first["costBasis"])

    def test_invalid_or_unknown_goal_does_not_change_holdings(self):
        for value in (None, 42, "x" * 501):
            with self.assertRaises(PortfolioError):
                update_goal("AAPL", value, self.database)
        with self.assertRaises(PortfolioError) as error:
            update_goal("MSFT", "Hold", self.database)
        self.assertEqual(error.exception.status, 404)
        self.assertEqual(list_positions(self.database)[0]["goalVersion"], 0)

    def test_concurrent_upgrade_and_duplicate_goal_save_are_safe(self):
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: update_goal("AAPL", "Hold", self.database), range(2)))
        self.assertEqual([result["goalVersion"] for result in results], [1, 1])
        self.assertEqual(len(list_positions(self.database)), 1)


if __name__ == "__main__":
    unittest.main()
