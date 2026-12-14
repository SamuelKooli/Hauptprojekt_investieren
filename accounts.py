"""Keep local accounts and sessions separate from each user's portfolio database."""

from contextlib import closing
import hashlib
import hmac
from pathlib import Path
import re
import secrets
import sqlite3
import time
import uuid


SESSION_SECONDS = 7 * 24 * 60 * 60
USERNAME_PATTERN = re.compile(r"[A-Za-z0-9_]{3,32}", re.ASCII)
USER_ID_PATTERN = re.compile(r"[a-f0-9]{32}", re.ASCII)
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)
SCRYPT_OPTIONS = {"n": 16384, "r": 8, "p": 1, "dklen": 64, "maxmem": 64 * 1024 * 1024}


class AccountError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def password_digest(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, **SCRYPT_OPTIONS)


def token_digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class AccountStore:
    def __init__(self, legacy_database, clock=time.time, *, import_legacy=True):
        self.legacy_database = Path(legacy_database).resolve()
        self.import_legacy = import_legacy
        self.database = self.legacy_database.parent / "accounts.sqlite3"
        self.users_directory = self.legacy_database.parent / "users"
        self.clock = clock
        if self.database == self.legacy_database:
            raise AccountError("The account database must be separate from the legacy portfolio.", 503)
        self.users_directory.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    username TEXT NOT NULL,
                    username_key TEXT NOT NULL UNIQUE,
                    password_salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
                CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
            """)
        # An unknown username still performs the same password-hashing work.
        self._dummy_salt = secrets.token_bytes(16)
        self._dummy_hash = password_digest("local-account-placeholder", self._dummy_salt)

    def _connect(self):
        connection = sqlite3.connect(self.database, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @staticmethod
    def _username(value):
        if not isinstance(value, str) or not USERNAME_PATTERN.fullmatch(value.strip()):
            raise AccountError("Use a username of 3–32 letters, numbers or underscores.")
        return value.strip()

    @staticmethod
    def _password(value):
        if not isinstance(value, str) or not 8 <= len(value) <= 128 or value.isspace():
            raise AccountError("Use a password of 8–128 characters.")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise AccountError("The password contains unsupported text.") from None
        return value

    @staticmethod
    def _public_user(row):
        return {"id": row["id"], "username": row["username"]}

    def _new_session(self, connection, user_id):
        now = int(self.clock())
        connection.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        token = secrets.token_urlsafe(32)
        connection.execute("INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                           (token_digest(token), user_id, now + SESSION_SECONDS))
        return token

    def needs_setup(self):
        with closing(self._connect()) as connection:
            return connection.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None

    def is_owner(self, user_id):
        # Registration is serialized, so row order identifies the installation's
        # first account even when two users have the same creation timestamp.
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT id FROM users ORDER BY rowid LIMIT 1").fetchone()
        return row is not None and row["id"] == user_id

    def _create_user_database(self, destination, import_legacy):
        if import_legacy:
            deadline = time.monotonic() + 10

            def progress(_status, _remaining, _total):
                if time.monotonic() > deadline:
                    raise AccountError("The existing portfolio is busy. Please try creating the account again.", 503)

            # SQLite backup includes committed WAL data and never modifies the original.
            source_uri = self.legacy_database.as_uri() + "?mode=ro"
            with closing(sqlite3.connect(source_uri, uri=True, timeout=5)) as source, \
                    closing(sqlite3.connect(destination, timeout=5)) as target:
                source.backup(target, pages=128, progress=progress, sleep=.05)
        else:
            with closing(sqlite3.connect(destination)):
                pass

    def register(self, username, password):
        username = self._username(username)
        password = self._password(password)
        salt = secrets.token_bytes(16)
        digest = password_digest(password, salt)
        user_id = uuid.uuid4().hex
        destination = self.users_directory / (user_id + ".sqlite3")
        created_file = False
        try:
            with closing(self._connect()) as connection, connection:
                # This lock also serializes first-account ownership across server processes.
                connection.execute("BEGIN IMMEDIATE")
                if connection.execute("SELECT 1 FROM users WHERE username_key = ?", (username.lower(),)).fetchone():
                    raise AccountError("That username is already taken.", 409)
                first_account = connection.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None
                imported = self.import_legacy and first_account and self.legacy_database.is_file()
                # Only a file created exclusively by this registration may be cleaned up.
                with destination.open("xb"):
                    pass
                created_file = True
                self._create_user_database(destination, imported)
                connection.execute(
                    "INSERT INTO users (id, username, username_key, password_salt, password_hash, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)", (user_id, username, username.lower(), salt, digest, int(self.clock())),
                )
                token = self._new_session(connection, user_id)
            return {"user": {"id": user_id, "username": username}, "token": token, "importedLegacy": imported}
        except Exception as error:
            if created_file and destination.parent.resolve() == self.users_directory.resolve():
                destination.unlink(missing_ok=True)
            if isinstance(error, AccountError):
                raise
            if isinstance(error, (sqlite3.Error, OSError)):
                raise AccountError("The account could not be created. Your existing portfolio has not been changed.", 503) from None
            raise

    def login(self, username, password):
        try:
            username = self._username(username)
            password = self._password(password)
        except AccountError:
            raise AccountError("The username or password is incorrect.", 401) from None
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT * FROM users WHERE username_key = ?", (username.lower(),)).fetchone()
        salt = row["password_salt"] if row else self._dummy_salt
        expected = row["password_hash"] if row else self._dummy_hash
        actual = password_digest(password, salt)
        if not hmac.compare_digest(actual, expected) or row is None:
            raise AccountError("The username or password is incorrect.", 401)
        with closing(self._connect()) as connection, connection:
            token = self._new_session(connection, row["id"])
        return {"user": self._public_user(row), "token": token}

    def authenticate(self, token):
        if not isinstance(token, str) or not TOKEN_PATTERN.fullmatch(token):
            return None
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT users.id, users.username FROM sessions JOIN users ON users.id = sessions.user_id "
                "WHERE sessions.token_hash = ? AND sessions.expires_at > ?", (token_digest(token), int(self.clock())),
            ).fetchone()
        return self._public_user(row) if row else None

    def logout(self, token):
        if not isinstance(token, str) or not TOKEN_PATTERN.fullmatch(token):
            return
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM sessions WHERE token_hash = ?", (token_digest(token),))

    def database_for(self, user_id):
        if not isinstance(user_id, str) or not USER_ID_PATTERN.fullmatch(user_id):
            raise AccountError("Account not found.", 404)
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise AccountError("Account not found.", 404)
        database = self.users_directory / (user_id + ".sqlite3")
        if not database.is_file():
            raise AccountError("The portfolio database is unavailable. Restore its backup before continuing.", 503)
        return database
