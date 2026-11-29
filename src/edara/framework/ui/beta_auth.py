"""Closed-beta authentication, invite codes, and Fernet-encrypted per-user BYOK secret vault.

Stored strictly in ``<data_root>/.workbench/platform_auth.db`` (0600 permissions),
completely separate from every scientific 32-table ``research.db``.
"""
from __future__ import annotations

import base64
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
from typing import Any, Sequence

import bcrypt
from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..domain.contracts import FrameworkError

SESSION_COOKIE_NAME = "edara_beta_session"
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,32}$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
DEFAULT_MAX_UPLOAD_MB = 30
DEFAULT_MAX_UPLOAD_FILES = 10

_CURRENT_BETA_USER: ContextVar[dict[str, Any] | None] = ContextVar("edara_current_beta_user", default=None)


def current_beta_user() -> dict[str, Any] | None:
    user = _CURRENT_BETA_USER.get()
    return dict(user) if isinstance(user, dict) else None


def current_beta_user_id() -> str | None:
    user = _CURRENT_BETA_USER.get()
    return str(user["user_id"]) if isinstance(user, dict) and user.get("user_id") else None


def set_current_beta_user(user: dict[str, Any] | None):
    return _CURRENT_BETA_USER.set(dict(user) if isinstance(user, dict) else None)


def reset_current_beta_user(token) -> None:
    _CURRENT_BETA_USER.reset(token)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def make_key_hint(secret: str) -> str:
    """Return a non-recoverable masked hint such as 'sk-****a1b2'."""
    s = str(secret or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "****" + s[-2:] if len(s) >= 2 else "****"
    prefix = s[:3] if len(s) >= 12 else ""
    return f"{prefix}****{s[-4:]}"


def parse_invite_specs(raw: str | Sequence[str] | None) -> list[tuple[str, int]]:
    """Parse invite code specs like 'LAB2026,TEAM2026:20' into [(code, max_uses), ...]."""
    if raw is None:
        return []
    tokens: list[str] = []
    if isinstance(raw, str):
        for part in re.split(r"[\s,;]+", raw):
            if part.strip():
                tokens.append(part.strip())
    else:
        for item in raw:
            if isinstance(item, str):
                for part in re.split(r"[\s,;]+", item):
                    if part.strip():
                        tokens.append(part.strip())
    parsed: list[tuple[str, int]] = []
    for tok in tokens:
        if ":" in tok:
            code, cap_raw = tok.rsplit(":", 1)
            code = code.strip()
            try:
                cap = max(0, int(cap_raw.strip()))
            except ValueError:
                code = tok.strip()
                cap = 0
        else:
            code = tok.strip()
            cap = 0
        if code:
            parsed.append((code, cap))
    return parsed


def _derive_fernet(master_key: str) -> Fernet:
    raw = str(master_key or "").strip()
    if len(raw) < 16:
        raise FrameworkError(
            "beta_master_key_invalid",
            "EDARA_SECRET_MASTER_KEY must be set (>=16 characters) when --beta-auth is enabled.",
        )
    digest = hashlib.sha256(b"edara-beta-vault-v1:" + raw.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


class BetaAuthStore:
    """Isolated SQLite store for beta users, invite codes, sessions, and Fernet-encrypted user secrets."""

    def __init__(
        self,
        db_path: Path,
        *,
        master_key: str,
        invite_specs: Sequence[tuple[str, int]] = (),
        session_ttl_hours: int = 168,
    ):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._fernet = _derive_fernet(master_key)
        self.session_ttl_hours = max(1, int(session_ttl_hours))
        self._lock = threading.RLock()
        self._init_schema()
        if invite_specs:
            self.seed_invite_codes(invite_specs)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS beta_users (
                        user_id TEXT PRIMARY KEY,
                        username TEXT NOT NULL UNIQUE,
                        password_hash TEXT NOT NULL,
                        role TEXT NOT NULL DEFAULT 'member',
                        invite_code_hash TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS beta_invite_codes (
                        code_hash TEXT PRIMARY KEY,
                        label TEXT NOT NULL DEFAULT '',
                        max_uses INTEGER NOT NULL DEFAULT 0,
                        used_count INTEGER NOT NULL DEFAULT 0,
                        active INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS beta_sessions (
                        token_hash TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL REFERENCES beta_users(user_id) ON DELETE CASCADE,
                        expires_at TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_beta_sessions_user ON beta_sessions(user_id);
                    CREATE TABLE IF NOT EXISTS beta_user_secrets (
                        user_id TEXT NOT NULL REFERENCES beta_users(user_id) ON DELETE CASCADE,
                        env_name TEXT NOT NULL,
                        ciphertext TEXT NOT NULL,
                        key_hint TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (user_id, env_name)
                    );
                    """
                )
                conn.commit()
            finally:
                conn.close()
            try:
                os.chmod(self.db_path, 0o600)
            except OSError:
                pass

    def seed_invite_codes(self, invite_specs: Sequence[tuple[str, int]]) -> int:
        inserted = 0
        stamp = _iso(_utcnow())
        with self._lock:
            conn = self._connect()
            try:
                for code, max_uses in invite_specs:
                    clean = str(code or "").strip()
                    if not clean:
                        continue
                    code_hash = _sha256_hex(clean)
                    label = clean[:4] + "****" if len(clean) > 4 else "****"
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO beta_invite_codes(code_hash, label, max_uses, used_count, active, created_at) "
                        "VALUES(?, ?, ?, 0, 1, ?)",
                        (code_hash, label, max(0, int(max_uses)), stamp),
                    )
                    if cur.rowcount:
                        inserted += 1
                conn.commit()
            finally:
                conn.close()
        return inserted

    def _create_session_locked(self, conn: sqlite3.Connection, user_id: str) -> tuple[str, str]:
        now_dt = _utcnow()
        expires = now_dt + timedelta(hours=self.session_ttl_hours)
        raw_token = secrets.token_urlsafe(32)
        conn.execute(
            "INSERT INTO beta_sessions(token_hash, user_id, expires_at, created_at) VALUES(?, ?, ?, ?)",
            (_sha256_hex(raw_token), user_id, _iso(expires), _iso(now_dt)),
        )
        return raw_token, _iso(expires)

    def register(self, username: str, password: str, invite_code: str) -> dict[str, Any]:
        uname = str(username or "").strip()
        if not USERNAME_RE.fullmatch(uname):
            raise FrameworkError(
                "invalid_username",
                "用户名须为 3–32 位字母、数字或 _ . - 字符。",
            )
        pwd = str(password or "")
        if len(pwd) < 8 or len(pwd) > 128:
            raise FrameworkError("invalid_password", "密码长度需在 8–128 位之间。")
        code = str(invite_code or "").strip()
        if not code:
            raise FrameworkError("invite_code_required", "请输入有效的内测邀请码。")

        code_hash = _sha256_hex(code)
        pwd_hash = bcrypt.hashpw(pwd.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("ascii")
        uid = "u-" + secrets.token_hex(8)
        stamp = _iso(_utcnow())

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                inv = conn.execute(
                    "SELECT code_hash, max_uses, used_count, active FROM beta_invite_codes WHERE code_hash=?",
                    (code_hash,),
                ).fetchone()
                if inv is None or int(inv["active"]) != 1:
                    conn.rollback()
                    raise FrameworkError("invite_code_invalid", "邀请码无效或已停用。")
                max_uses = int(inv["max_uses"])
                used_count = int(inv["used_count"])
                if max_uses > 0 and used_count >= max_uses:
                    conn.rollback()
                    raise FrameworkError("invite_code_exhausted", "该邀请码已达到最大使用次数。")
                existing = conn.execute(
                    "SELECT 1 FROM beta_users WHERE lower(username)=lower(?)",
                    (uname,),
                ).fetchone()
                if existing is not None:
                    conn.rollback()
                    raise FrameworkError("username_taken", "该用户名已被注册，请换一个或直接登录。")
                conn.execute(
                    "UPDATE beta_invite_codes SET used_count = used_count + 1 WHERE code_hash=?",
                    (code_hash,),
                )
                conn.execute(
                    "INSERT INTO beta_users(user_id, username, password_hash, role, invite_code_hash, created_at) "
                    "VALUES(?, ?, ?, 'member', ?, ?)",
                    (uid, uname, pwd_hash, code_hash, stamp),
                )
                token, expires_at = self._create_session_locked(conn, uid)
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()
        return {
            "user": {"user_id": uid, "username": uname, "role": "member", "created_at": stamp},
            "token": token,
            "expires_at": expires_at,
        }

    def login(self, username: str, password: str) -> dict[str, Any]:
        uname = str(username or "").strip()
        pwd = str(password or "")
        if not uname or not pwd:
            raise FrameworkError("invalid_credentials", "请输入用户名和密码。")
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT user_id, username, password_hash, role, created_at FROM beta_users WHERE lower(username)=lower(?)",
                    (uname,),
                ).fetchone()
                if row is None or not bcrypt.checkpw(pwd.encode("utf-8"), str(row["password_hash"]).encode("ascii")):
                    raise FrameworkError("invalid_credentials", "用户名或密码不正确。")
                token, expires_at = self._create_session_locked(conn, str(row["user_id"]))
                conn.commit()
            finally:
                conn.close()
        return {
            "user": {
                "user_id": str(row["user_id"]),
                "username": str(row["username"]),
                "role": str(row["role"]),
                "created_at": str(row["created_at"]),
            },
            "token": token,
            "expires_at": expires_at,
        }

    def verify_session(self, raw_token: str | None) -> dict[str, Any] | None:
        tok = str(raw_token or "").strip()
        if not tok:
            return None
        token_hash = _sha256_hex(tok)
        now_iso = _iso(_utcnow())
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT s.expires_at, u.user_id, u.username, u.role, u.created_at "
                    "FROM beta_sessions s JOIN beta_users u ON u.user_id = s.user_id "
                    "WHERE s.token_hash=?",
                    (token_hash,),
                ).fetchone()
                if row is None:
                    return None
                if str(row["expires_at"]) <= now_iso:
                    conn.execute("DELETE FROM beta_sessions WHERE token_hash=?", (token_hash,))
                    conn.commit()
                    return None
                return {
                    "user_id": str(row["user_id"]),
                    "username": str(row["username"]),
                    "role": str(row["role"]),
                    "created_at": str(row["created_at"]),
                }
            finally:
                conn.close()

    def logout(self, raw_token: str | None) -> None:
        tok = str(raw_token or "").strip()
        if not tok:
            return
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM beta_sessions WHERE token_hash=?", (_sha256_hex(tok),))
                conn.commit()
            finally:
                conn.close()

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT user_id, username, role, created_at FROM beta_users WHERE user_id=?",
                    (user_id,),
                ).fetchone()
                return dict(row) if row is not None else None
            finally:
                conn.close()

    def put_secret(self, user_id: str, env_name: str, plaintext_key: str) -> dict[str, Any]:
        env = str(env_name or "").strip()
        if not ENV_NAME_RE.fullmatch(env):
            raise FrameworkError("invalid_credential_reference", "环境变量名必须为大写字母与下划线（如 DASHSCOPE_API_KEY）。")
        secret = str(plaintext_key or "").strip()
        if len(secret) < 4 or len(secret) > 4096:
            raise FrameworkError("invalid_secret_value", "API Key 不能为空或超过长度限制。")
        ciphertext = self._fernet.encrypt(secret.encode("utf-8")).decode("ascii")
        hint = make_key_hint(secret)
        stamp = _iso(_utcnow())
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO beta_user_secrets(user_id, env_name, ciphertext, key_hint, updated_at) "
                    "VALUES(?, ?, ?, ?, ?) "
                    "ON CONFLICT(user_id, env_name) DO UPDATE SET ciphertext=excluded.ciphertext, "
                    "key_hint=excluded.key_hint, updated_at=excluded.updated_at",
                    (user_id, env, ciphertext, hint, stamp),
                )
                conn.commit()
            finally:
                conn.close()
        return {"env_name": env, "configured": True, "key_hint": hint, "updated_at": stamp}

    def list_secrets(self, user_id: str) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT env_name, key_hint, updated_at FROM beta_user_secrets WHERE user_id=? ORDER BY env_name",
                    (user_id,),
                ).fetchall()
                return [
                    {
                        "env_name": str(r["env_name"]),
                        "configured": True,
                        "key_hint": str(r["key_hint"]),
                        "updated_at": str(r["updated_at"]),
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    def delete_secret(self, user_id: str, env_name: str) -> bool:
        env = str(env_name or "").strip()
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "DELETE FROM beta_user_secrets WHERE user_id=? AND env_name=?",
                    (user_id, env),
                )
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def decrypt_user_secrets(self, user_id: str) -> dict[str, str]:
        """Server-internal decryption for binding ContextVar scoped_credentials only."""
        out: dict[str, str] = {}
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT env_name, ciphertext FROM beta_user_secrets WHERE user_id=?",
                    (user_id,),
                ).fetchall()
            finally:
                conn.close()
        for r in rows:
            try:
                plain = self._fernet.decrypt(str(r["ciphertext"]).encode("ascii")).decode("utf-8")
                if plain.strip():
                    out[str(r["env_name"])] = plain.strip()
            except InvalidToken:
                continue
        return out


class UserScopedProfileStore:
    """Transparent per-user ProfileStore proxy so beta users never see or overwrite each other's profiles."""

    def __init__(self, data_root: Path):
        self.data_root = Path(data_root).resolve()
        self._stores: dict[str, Any] = {}
        self._lock = threading.Lock()

    def _for_user(self, user_id: str | None = None):
        from .profiles import ProfileStore

        uid = user_id or current_beta_user_id()
        if not uid:
            raise FrameworkError("authentication_required", "请先登录后再访问个人模型配置。")
        with self._lock:
            store = self._stores.get(uid)
            if store is None:
                user_root = (self.data_root / "users" / uid).resolve()
                user_root.mkdir(parents=True, exist_ok=True)
                store = ProfileStore(user_root)
                self._stores[uid] = store
            return store

    @property
    def writable(self) -> bool:
        return True

    def __getattr__(self, name: str):
        return getattr(self._for_user(), name)


async def read_validated_pdf_uploads(
    uploads: Sequence[Any],
    dest_dir: Path,
    *,
    max_bytes: int = DEFAULT_MAX_UPLOAD_MB * 1024 * 1024,
    max_files: int = DEFAULT_MAX_UPLOAD_FILES,
    ignore_non_pdf: bool = False,
) -> list[Path]:
    """Stream-read uploaded PDFs with hard per-file byte limit, file count cap, and %PDF- magic check."""
    items = [u for u in (uploads or ()) if getattr(u, "filename", None) or hasattr(u, "read")]
    if len(items) > max_files:
        raise HTTPException(
            400,
            {"code": "too_many_files", "message": f"单次最多上传 {max_files} 篇 PDF 种子论文。"},
        )
    paths: list[Path] = []
    seen_names: set[str] = set()
    for idx, upload in enumerate(items):
        raw_name = Path(getattr(upload, "filename", None) or f"paper-{idx + 1}.pdf").name
        if not raw_name.lower().endswith(".pdf"):
            if ignore_non_pdf:
                continue
            raise HTTPException(400, {"code": "unsupported_file", "message": f"仅支持 PDF 文件：{raw_name}"})
        safe_name = raw_name
        stem, suffix = Path(raw_name).stem, Path(raw_name).suffix
        counter = 1
        while safe_name in seen_names:
            counter += 1
            safe_name = f"{stem}-{counter}{suffix}"
        seen_names.add(safe_name)

        chunks: list[bytes] = []
        total = 0
        header_checked = False
        while True:
            chunk = await upload.read(65536)
            if not chunk:
                break
            if not header_checked:
                header_checked = True
                if not chunk.startswith(b"%PDF-"):
                    raise HTTPException(
                        400,
                        {"code": "invalid_pdf_header", "message": f"文件不是有效的 PDF 文档：{raw_name}"},
                    )
            total += len(chunk)
            if max_bytes > 0 and total > max_bytes:
                limit_mb = max(1, round(max_bytes / (1024 * 1024)))
                raise HTTPException(
                    413,
                    {"code": "pdf_upload_too_large", "message": f"PDF 超过单文件大小上限（{limit_mb} MB）：{raw_name}"},
                )
            chunks.append(chunk)
        if total == 0:
            if ignore_non_pdf:
                continue
            raise HTTPException(400, {"code": "empty_pdf_upload", "message": f"上传的 PDF 为空：{raw_name}"})
        target = dest_dir / safe_name
        target.write_bytes(b"".join(chunks))
        paths.append(target)
    return paths


class BetaRegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=8, max_length=128)
    invite_code: str = Field(min_length=1, max_length=128)


class BetaLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class BetaSecretPutRequest(BaseModel):
    env_name: str = Field(min_length=2, max_length=64)
    api_key: str = Field(min_length=4, max_length=4096)


def _cookie_secure(request: Request) -> bool:
    if os.environ.get("EDARA_COOKIE_SECURE", "").strip() in {"1", "true", "TRUE", "yes"}:
        return True
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").lower()
    return proto == "https"


def _set_session_cookie(response: Response, request: Request, token: str, ttl_hours: int) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(request),
        path="/",
    )


def register_beta_auth_routes(app: FastAPI, auth_store: BetaAuthStore) -> None:
    def _auth_http_error(err: FrameworkError) -> HTTPException:
        status = 401 if err.code in {"invalid_credentials", "authentication_required"} else 409 if err.code in {"username_taken", "invite_code_exhausted"} else 400
        return HTTPException(status, {"code": err.code, "message": str(err)})

    @app.get("/api/auth/me")
    def auth_me():
        user = current_beta_user()
        if user is None:
            return {"authenticated": False, "auth_required": True, "user": None, "secrets": []}
        return {
            "authenticated": True,
            "auth_required": True,
            "user": user,
            "secrets": auth_store.list_secrets(user["user_id"]),
        }

    @app.post("/api/auth/register")
    def auth_register(req: BetaRegisterRequest, request: Request, response: Response):
        try:
            res = auth_store.register(req.username, req.password, req.invite_code)
        except FrameworkError as err:
            raise _auth_http_error(err) from err
        _set_session_cookie(response, request, res["token"], auth_store.session_ttl_hours)
        return {"authenticated": True, "user": res["user"], "secrets": []}

    @app.post("/api/auth/login")
    def auth_login(req: BetaLoginRequest, request: Request, response: Response):
        try:
            res = auth_store.login(req.username, req.password)
        except FrameworkError as err:
            raise _auth_http_error(err) from err
        _set_session_cookie(response, request, res["token"], auth_store.session_ttl_hours)
        return {
            "authenticated": True,
            "user": res["user"],
            "secrets": auth_store.list_secrets(res["user"]["user_id"]),
        }

    @app.post("/api/auth/logout")
    def auth_logout(request: Request, response: Response):
        auth_store.logout(request.cookies.get(SESSION_COOKIE_NAME))
        response.delete_cookie(SESSION_COOKIE_NAME, path="/")
        return {"authenticated": False}

    @app.get("/api/auth/secrets")
    def auth_list_secrets():
        uid = current_beta_user_id()
        if not uid:
            raise HTTPException(401, {"code": "authentication_required", "message": "请先登录"})
        return {"secrets": auth_store.list_secrets(uid)}

    @app.put("/api/auth/secrets")
    def auth_put_secret(req: BetaSecretPutRequest):
        uid = current_beta_user_id()
        if not uid:
            raise HTTPException(401, {"code": "authentication_required", "message": "请先登录"})
        try:
            saved = auth_store.put_secret(uid, req.env_name, req.api_key)
        except FrameworkError as err:
            raise _auth_http_error(err) from err
        return {"secret": saved, "secrets": auth_store.list_secrets(uid)}

    @app.delete("/api/auth/secrets/{env_name}")
    def auth_delete_secret(env_name: str):
        uid = current_beta_user_id()
        if not uid:
            raise HTTPException(401, {"code": "authentication_required", "message": "请先登录"})
        deleted = auth_store.delete_secret(uid, env_name)
        return {"deleted": deleted, "secrets": auth_store.list_secrets(uid)}
