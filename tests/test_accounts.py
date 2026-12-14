"""Exercise local registration, private databases and hashed expiring sessions."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from accounts import AccountError, AccountStore, SESSION_SECONDS, token_digest
from portfolio import add_position, list_positions, update_goal


PASSWORD = "a private test password"


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.legacy = Path(self.directory.name) / "market_cache.sqlite3"
        self.now = 1800000000
        self.store = AccountStore(self.legacy, clock=lambda: self.now)

    def populate_legacy(self):
        add_position({"symbol": "AAPL", "quantity": "1.12345678", "averagePrice": "100.00000001", "currency": "CHF"},
                     {"symbol": "AAPL", "name": "Apple", "exchange": "NASDAQ", "instrumentType": "EQUITY"},
                     self.legacy)
        update_goal("AAPL", "Hold for three years", self.legacy)
        with closing(sqlite3.connect(self.legacy)) as connection, connection:
            connection.execute("CREATE TABLE legacy_chat_fixture (id TEXT PRIMARY KEY, history TEXT NOT NULL)")
            connection.execute("INSERT INTO legacy_chat_fixture VALUES (?, ?)", ("stock:AAPL", "Saved research history"))
        return list_positions(self.legacy)

    def test_registration_creates_empty_private_database_and_session(self):
        self.assertTrue(self.store.needs_setup())
        result = self.store.register("First_User", PASSWORD)
        self.assertFalse(result["importedLegacy"])
        self.assertFalse(self.store.needs_setup())
        self.assertEqual(self.store.authenticate(result["token"]), result["user"])
        private = self.store.database_for(result["user"]["id"])
        self.assertEqual(private.parent, self.store.users_directory)
        self.assertEqual(list_positions(private), [])
        self.assertFalse(self.legacy.exists())

    def test_passwords_and_session_tokens_are_not_stored_as_plaintext(self):
        first = self.store.register("First", PASSWORD)
        second = self.store.register("Second", PASSWORD)
        with closing(sqlite3.connect(self.store.database)) as connection:
            users = connection.execute("SELECT password_salt, password_hash FROM users ORDER BY username").fetchall()
            sessions = connection.execute("SELECT token_hash FROM sessions").fetchall()
        self.assertNotEqual(users[0][0], users[1][0])
        self.assertNotEqual(users[0][1], users[1][1])
        self.assertEqual([len(row[0]) for row in users], [16, 16])
        self.assertEqual([len(row[1]) for row in users], [64, 64])
        self.assertIn((token_digest(first["token"]),), sessions)
        for row in users + sessions:
            for value in row:
                encoded = value if isinstance(value, bytes) else value.encode()
                self.assertNotIn(PASSWORD.encode(), encoded)
                self.assertNotIn(first["token"].encode(), encoded)
                self.assertNotIn(second["token"].encode(), encoded)

    def test_usernames_are_case_insensitive_and_display_case_is_preserved(self):
        result = self.store.register("  My_Name  ", PASSWORD)
        logged_in = self.store.login("my_name", PASSWORD)
        self.assertEqual(logged_in["user"], result["user"])
        self.assertEqual(logged_in["user"]["username"], "My_Name")
        with self.assertRaises(AccountError) as failed:
            self.store.register("MY_NAME", PASSWORD)
        self.assertEqual(failed.exception.status, 409)
        self.assertEqual(len(list(self.store.users_directory.glob("*.sqlite3"))), 1)

    def test_invalid_registration_does_not_create_an_account(self):
        for username, password in [("ab", PASSWORD), ("contains space", PASSWORD), ("åbc", PASSWORD),
                                   ("a" * 33, PASSWORD), (None, PASSWORD), ("Valid", "short"),
                                   ("Valid", " " * 10), ("Valid", "a" * 129), ("Valid", None),
                                   ("Valid", "abcdefgh\ud800")]:
            with self.subTest(username=username), self.assertRaises(AccountError):
                self.store.register(username, password)
        self.assertTrue(self.store.needs_setup())
        self.assertEqual(list(self.store.users_directory.glob("*.sqlite3")), [])

    def test_wrong_and_unknown_credentials_have_the_same_public_error(self):
        self.store.register("Known", PASSWORD)
        messages = []
        for username, password in [("Known", "wrong password"), ("Unknown", PASSWORD), ("bad name", PASSWORD),
                                   ("Known", None)]:
            with self.assertRaises(AccountError) as failed:
                self.store.login(username, password)
            self.assertEqual(failed.exception.status, 401)
            messages.append(str(failed.exception))
        self.assertEqual(len(set(messages)), 1)

    def test_sessions_expire_and_logout_invalidates_only_that_session(self):
        registered = self.store.register("Tester", PASSWORD)
        second = self.store.login("Tester", PASSWORD)
        self.assertNotEqual(registered["token"], second["token"])
        self.store.logout(registered["token"])
        self.assertIsNone(self.store.authenticate(registered["token"]))
        self.assertEqual(self.store.authenticate(second["token"]), second["user"])
        self.now += SESSION_SECONDS
        self.assertIsNone(self.store.authenticate(second["token"]))

    def test_tampered_and_malformed_tokens_cannot_authenticate(self):
        registered = self.store.register("Tester", PASSWORD)
        token = registered["token"]
        changed = ("a" if token[0] != "a" else "b") + token[1:]
        for value in (None, "", "x" * 1000, [], changed):
            self.assertIsNone(self.store.authenticate(value))
            self.store.logout(value)
        self.assertEqual(self.store.authenticate(token), registered["user"])

    def test_first_account_imports_legacy_data_and_other_accounts_start_empty(self):
        original = self.populate_legacy()
        first = self.store.register("Owner", PASSWORD)
        second = self.store.register("Empty", PASSWORD)
        first_database = self.store.database_for(first["user"]["id"])
        second_database = self.store.database_for(second["user"]["id"])
        self.assertTrue(first["importedLegacy"])
        self.assertFalse(second["importedLegacy"])
        self.assertEqual(list_positions(first_database), original)
        self.assertEqual(list_positions(second_database), [])
        with closing(sqlite3.connect(first_database)) as connection:
            history = connection.execute("SELECT history FROM legacy_chat_fixture").fetchone()[0]
        self.assertEqual(history, "Saved research history")
        update_goal("AAPL", "Changed only in owner's account", first_database)
        self.assertEqual(list_positions(self.legacy), original)
        self.assertEqual(list_positions(second_database), [])

    def test_sessions_and_database_ownership_survive_store_restart(self):
        result = self.store.register("Tester", PASSWORD)
        expected = self.store.database_for(result["user"]["id"])
        restarted = AccountStore(self.legacy, clock=lambda: self.now)
        self.assertEqual(restarted.authenticate(result["token"]), result["user"])
        self.assertEqual(restarted.database_for(result["user"]["id"]), expected)
        self.assertEqual(restarted.login("Tester", PASSWORD)["user"], result["user"])

    def test_database_lookup_rejects_unknown_ids_and_path_traversal(self):
        for value in (None, "../market_cache", "0" * 32, "A" * 32, "0" * 33):
            with self.assertRaises(AccountError) as failed:
                self.store.database_for(value)
            self.assertEqual(failed.exception.status, 404)

    def test_missing_private_database_is_not_silently_recreated(self):
        result = self.store.register("Tester", PASSWORD)
        database = self.store.database_for(result["user"]["id"])
        database.unlink()
        with self.assertRaises(AccountError) as failed:
            self.store.database_for(result["user"]["id"])
        self.assertEqual(failed.exception.status, 503)
        self.assertFalse(database.exists())

    def test_concurrent_first_registrations_import_legacy_only_once(self):
        original = self.populate_legacy()
        other_store = AccountStore(self.legacy, clock=lambda: self.now)
        with ThreadPoolExecutor(max_workers=2) as executor:
            tasks = [executor.submit(store.register, username, PASSWORD)
                     for store, username in [(self.store, "Alice"), (other_store, "Bob")]]
            results = [task.result() for task in tasks]
        self.assertEqual(sum(result["importedLegacy"] for result in results), 1)
        for result in results:
            positions = list_positions(self.store.database_for(result["user"]["id"]))
            self.assertEqual(positions, original if result["importedLegacy"] else [])
            self.assertEqual(self.store.authenticate(result["token"]), result["user"])

    def test_concurrent_duplicate_registration_does_not_leave_private_files(self):
        def register():
            try:
                return self.store.register("SameName", PASSWORD)
            except AccountError as error:
                return error.status
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: register(), range(2)))
        self.assertEqual(sum(isinstance(result, dict) for result in results), 1)
        self.assertIn(409, results)
        self.assertEqual(len(list(self.store.users_directory.glob("*.sqlite3"))), 1)

    def test_failed_import_rolls_back_first_account_and_preserves_original(self):
        original = self.populate_legacy()
        with patch.object(self.store, "_create_user_database", side_effect=sqlite3.DatabaseError("Private failure")):
            with self.assertRaises(AccountError) as failed:
                self.store.register("Owner", PASSWORD)
        self.assertEqual(failed.exception.status, 503)
        self.assertNotIn("Private failure", str(failed.exception))
        self.assertTrue(self.store.needs_setup())
        self.assertEqual(list(self.store.users_directory.glob("*.sqlite3")), [])
        self.assertEqual(list_positions(self.legacy), original)
        result = self.store.register("Owner", PASSWORD)
        self.assertTrue(result["importedLegacy"])

    def test_filename_collision_never_deletes_existing_user_data(self):
        first = self.store.register("First", PASSWORD)
        database = self.store.database_for(first["user"]["id"])
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE marker (value TEXT)")
            connection.execute("INSERT INTO marker VALUES ('Keep this data')")
        with patch("accounts.uuid.uuid4", return_value=SimpleNamespace(hex=first["user"]["id"])):
            with self.assertRaises(AccountError):
                self.store.register("Second", PASSWORD)
        with closing(sqlite3.connect(database)) as connection:
            self.assertEqual(connection.execute("SELECT value FROM marker").fetchone()[0], "Keep this data")
        self.assertEqual(self.store.authenticate(first["token"]), first["user"])


if __name__ == "__main__":
    unittest.main()
