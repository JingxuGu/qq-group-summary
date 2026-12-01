"""Private account registry, distinct from each account's QQ archive."""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from cryptography.fernet import Fernet

NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{2,31}\Z")
SESSION_TTL = 7 * 86400


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(value, salt):
    return hashlib.scrypt(value.encode(), salt=salt, n=32768, r=8, p=1, maxmem=67108864)


class Accounts:
    def __init__(self, directory: Path):
        self.directory = directory
        self.path = directory / "accounts.sqlite3"
        self.cipher = Fernet((directory / "encryption.key").read_bytes())

    @classmethod
    def initialize(cls, directory):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = directory / "encryption.key"
        if not key.exists():
            with os.fdopen(os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(Fernet.generate_key())
        store = cls(directory)
        with store.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS accounts (
                    id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE,
                    salt BLOB NOT NULL, password BLOB NOT NULL,
                    provider TEXT NOT NULL DEFAULT 'local', base_url TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '', api_key BLOB);
                CREATE TABLE IF NOT EXISTS profiles (
                    account INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
                    display_name TEXT NOT NULL DEFAULT '', recovery_hash TEXT);
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY, account INTEGER NOT NULL REFERENCES accounts(id), expires INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS invites (token TEXT PRIMARY KEY, expires INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS attempts (ip TEXT PRIMARY KEY, n INTEGER NOT NULL, until INTEGER NOT NULL);
            """)
        return store

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.path, timeout=8)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def create(self, username, password, *, invite=None, bootstrap=False):
        username = username.lower().strip()
        if not NAME.fullmatch(username) or not 12 <= len(password) <= 128:
            raise ValueError("Use a 3–32 character username and a 12–128 character password.")
        salt = secrets.token_bytes(16)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if bootstrap:
                if db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
                    raise ValueError("Owner already exists")
            elif not db.execute("SELECT 1 FROM accounts WHERE id=1").fetchone():
                raise ValueError("Registration is available after the owner has set up Folio.")
            elif invite is not None and not db.execute(
                "DELETE FROM invites WHERE token=? AND expires>?", (digest(invite), time.time())
            ).rowcount:
                raise ValueError("Invalid or expired invitation")
            if not bootstrap and db.execute("SELECT max(id) FROM accounts").fetchone()[0] >= 999:
                raise ValueError("No more workspaces are available.")
            try:
                return db.execute("INSERT INTO accounts(username,salt,password) VALUES(?,?,?)",
                                  (username, salt, password_hash(password, salt))).lastrowid
            except sqlite3.IntegrityError as exc:
                raise ValueError("Username unavailable") from exc

    def invite(self):
        value = secrets.token_urlsafe(24)
        with self.db() as db:
            db.execute("DELETE FROM invites WHERE expires<=?", (time.time(),))
            db.execute("INSERT INTO invites VALUES(?,?)", (digest(value), time.time()+86400))
        return value

    def limit_attempts(self, key, maximum=15):
        now = time.time()
        with self.db() as db:
            db.execute("DELETE FROM attempts WHERE until<=?", (now,))
            db.execute("INSERT INTO attempts VALUES(?,1,?) ON CONFLICT(ip) DO UPDATE SET n=n+1",
                       (key, now+300))
            count = db.execute("SELECT n FROM attempts WHERE ip=?", (key,)).fetchone()[0]
        if count > maximum:
            raise ValueError("Too many attempts. Try again in five minutes.")

    def login(self, username, password, ip):
        self.limit_attempts(ip)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id,salt,password FROM accounts WHERE username=?", (username.lower().strip(),)).fetchone()
            supplied = password_hash(password, row["salt"] if row else bytes(16))
            if not row or not hmac.compare_digest(supplied, row["password"]):
                raise ValueError("Incorrect username or password")
            db.execute("DELETE FROM attempts WHERE ip=?", (ip,))
            return self._session(db, row["id"])

    @staticmethod
    def _session(db, account):
        value = secrets.token_urlsafe(32)
        db.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
        db.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(value), account, time.time()+SESSION_TTL))
        return value

    def session(self, account):
        with self.db() as db:
            return self._session(db, account)

    def principal(self, token):
        with self.db() as db:
            row = db.execute("""SELECT a.id,a.username,coalesce(p.display_name,'') AS display_name,
                (p.recovery_hash IS NOT NULL) AS has_recovery FROM sessions s JOIN accounts a ON a.id=s.account
                LEFT JOIN profiles p ON p.account=a.id
                WHERE s.token=? AND s.expires>?""",(digest(token), time.time())).fetchone()
        return dict(row) if row else None

    def logout(self, token):
        with self.db() as db:
            db.execute("DELETE FROM sessions WHERE token=?", (digest(token),))

    def change_password(self, uid, current, new):
        if not 12 <= len(new) <= 128:
            raise ValueError("Use a password with 12–128 characters.")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT salt,password FROM accounts WHERE id=?", (uid,)).fetchone()
            if not hmac.compare_digest(password_hash(current,row["salt"]), row["password"]):
                raise ValueError("Current password is incorrect.")
            self._set_password(db, uid, new)
            return self._session(db, uid)

    @staticmethod
    def _set_password(db, uid, new):
        salt = secrets.token_bytes(16)
        db.execute("UPDATE accounts SET salt=?,password=? WHERE id=?", (salt,password_hash(new,salt),uid))
        db.execute("DELETE FROM sessions WHERE account=?", (uid,))

    def edit_profile(self, uid, username, display_name, current):
        username = username.strip().lower()
        display_name = display_name.strip()
        if not NAME.fullmatch(username) or len(display_name)>64:
            raise ValueError("Check your username and display name.")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT username,password,salt FROM accounts WHERE id=?", (uid,)).fetchone()
            if username != row["username"]:
                if not current or not hmac.compare_digest(password_hash(current,row["salt"]),row["password"]):
                    raise ValueError("Enter your current Folio password to change your username.")
                try:
                    db.execute("UPDATE accounts SET username=? WHERE id=?", (username,uid))
                except sqlite3.IntegrityError as exc:
                    raise ValueError("Username unavailable") from exc
            db.execute("""INSERT INTO profiles(account,display_name) VALUES(?,?) ON CONFLICT(account)
                          DO UPDATE SET display_name=excluded.display_name""", (uid,display_name))
        return {"username":username,"display_name":display_name}

    def issue_recovery_code(self, uid, password):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT salt,password FROM accounts WHERE id=?", (uid,)).fetchone()
            if not hmac.compare_digest(password_hash(password,row["salt"]),row["password"]):
                raise ValueError("Current password is incorrect.")
            code = secrets.token_urlsafe(24)
            db.execute("""INSERT INTO profiles(account,recovery_hash) VALUES(?,?) ON CONFLICT(account)
                          DO UPDATE SET recovery_hash=excluded.recovery_hash""", (uid,digest(code)))
            return code

    def reset_password(self, username, code, new):
        if not 12 <= len(new) <= 128:
            raise ValueError("Use a password with 12–128 characters.")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT a.id,p.recovery_hash FROM accounts a JOIN profiles p ON p.account=a.id
                                WHERE a.username=?""", (username.strip().lower(),)).fetchone()
            if not row or not row["recovery_hash"] or not hmac.compare_digest(row["recovery_hash"],digest(code.strip())):
                raise ValueError("The username or recovery code is incorrect.")
            self._set_password(db, row["id"], new)
            db.execute("UPDATE profiles SET recovery_hash=NULL WHERE account=?", (row["id"],))

    def settings(self, uid):
        with self.db() as db:
            row = db.execute("SELECT provider,base_url,model,api_key FROM accounts WHERE id=?", (uid,)).fetchone()
        preview = ""
        if row["api_key"]:
            key = self.cipher.decrypt(row["api_key"]).decode()
            preview = key[:6] + "**********" + key[-4:] if len(key) >= 20 else "**********"
        return {"provider": row["provider"], "base_url": row["base_url"], "model": row["model"],
                "key_saved": bool(row["api_key"]), "key_preview": preview}

    def configure(self, uid, provider, base_url="", model="", key=""):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if provider == "local":
                db.execute("UPDATE accounts SET provider='local' WHERE id=?", (uid,))
                return
            row = db.execute("SELECT base_url,api_key FROM accounts WHERE id=?", (uid,)).fetchone()
            stored = self.cipher.encrypt(key.encode()) if key else row["api_key"]
            if not stored or (not key and base_url != row["base_url"]):
                raise ValueError("Enter an API key for this endpoint.")
            db.execute("UPDATE accounts SET provider='custom',base_url=?,model=?,api_key=? WHERE id=?",
                       (base_url, model, stored, uid))

    def local_provider(self):
        from app.account_models import AccountProvider, LOCAL_BASE_URL, LOCAL_KEY_FILE, LOCAL_MODEL
        key_path = self.directory / LOCAL_KEY_FILE
        if not key_path.is_file():
            from app.llm.provider import LocalModelUnavailable
            raise LocalModelUnavailable("The local Qwen gateway credential has not been configured.")
        return AccountProvider("local-qwen", LOCAL_MODEL,
                               LOCAL_BASE_URL, key_path.read_text().strip(), local=True)

    def provider_for(self, uid):
        from app.account_models import AccountProvider
        with self.db() as db:
            row = db.execute("SELECT * FROM accounts WHERE id=?", (uid,)).fetchone()
        if row["provider"] == "local":
            return self.local_provider()
        return AccountProvider("custom",row["model"],row["base_url"],self.cipher.decrypt(row["api_key"]).decode())
