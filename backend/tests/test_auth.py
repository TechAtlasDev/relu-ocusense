from app.auth import LOCKOUT_SECONDS, MAX_FAILURES, AuthManager, AuthResult, generate_key, hash_key
from app.state import StateStore


def manager(tmp_path, key="correcta"):
    store = StateStore(tmp_path)
    store.data.key_hash = hash_key(key) if key else None
    now = [1000.0]
    return AuthManager(store, idle_seconds=60, clock=lambda: now[0]), store, now


def test_first_valid_key_binds_owner_and_locks_out_everyone_else(tmp_path):
    auth, _, _ = manager(tmp_path)
    assert auth.login(1, "mala") is AuthResult.DENIED
    assert not auth.is_authenticated(1)
    assert auth.login(1, "correcta") is AuthResult.OK
    assert auth.is_authenticated(1)
    assert StateStore(tmp_path).data.owner_id == 1
    # Otra cuenta con la clave correcta recibe la misma respuesta que con una mala.
    assert auth.login(2, "correcta") is AuthResult.DENIED
    assert not auth.is_authenticated(2)


def test_idle_session_expires_and_activity_extends_it(tmp_path):
    auth, _, now = manager(tmp_path)
    auth.login(1, "correcta")
    now[0] += 50
    auth.touch(1)
    now[0] += 50
    assert auth.is_authenticated(1)
    now[0] += 61
    assert not auth.is_authenticated(1)


def test_lockout_blocks_even_the_right_key(tmp_path):
    auth, _, now = manager(tmp_path)
    for _ in range(MAX_FAILURES):
        auth.login(1, "mala")
    assert auth.login(1, "correcta") is AuthResult.LOCKED
    now[0] += LOCKOUT_SECONDS + 1
    assert auth.login(1, "correcta") is AuthResult.OK


def test_without_key_nobody_gets_in(tmp_path):
    auth, _, _ = manager(tmp_path, key=None)
    assert auth.login(1, "") is AuthResult.NOT_CONFIGURED


def test_state_file_is_private_and_never_holds_the_key(tmp_path):
    key = generate_key()
    auth, store, _ = manager(tmp_path, key)
    auth.login(1, key)
    assert store.path.stat().st_mode & 0o777 == 0o600
    assert key not in store.path.read_text()
