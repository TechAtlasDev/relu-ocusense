from app.auth import LOCKOUT_SECONDS, MAX_FAILURES, REQUEST_SECONDS, AuthManager, AuthResult, generate_key, hash_key
from app.state import StateStore


def manager(tmp_path, key="correcta"):
    store = StateStore(tmp_path)
    store.data.key_hash = hash_key(key) if key else None
    now = [1000.0]
    return AuthManager(store, idle_seconds=60, clock=lambda: now[0]), store, now


def test_first_valid_key_binds_owner_and_nobody_else_enters_alone(tmp_path):
    auth, _, _ = manager(tmp_path)
    assert auth.login(1, "mala") is AuthResult.DENIED
    assert not auth.is_authenticated(1)
    assert auth.login(1, "correcta") is AuthResult.OK
    assert auth.is_authenticated(1)
    assert StateStore(tmp_path).data.owner_id == 1
    # Con la clave correcta, otra cuenta solo puede pedir acceso.
    assert auth.login(2, "mala") is AuthResult.DENIED
    assert auth.login(2, "correcta") is AuthResult.PENDING
    assert not auth.is_authenticated(2) and not auth.is_trusted(2) and auth.approved() == {}


def test_approved_account_has_its_own_session_and_can_be_removed(tmp_path):
    auth, store, now = manager(tmp_path)
    assert auth.approve(2) is None, "sin petición no hay nada que aprobar"
    auth.login(1, "correcta")
    auth.login(2, "correcta", "Ana")
    now[0] += REQUEST_SECONDS + 1
    assert auth.approve(2) is None, "la petición caduca"
    auth.login(2, "correcta", "Ana")
    assert auth.approve(2).name == "Ana" and auth.is_authenticated(2) and not auth.is_authenticated(1)
    assert auth.approve(2) is None and not auth.is_owner(2)
    store.reload()
    auth.login(1, "correcta")
    auth.logout(2)
    assert auth.is_authenticated(1) and not auth.is_authenticated(2) and auth.anyone_inside()
    assert auth.login(2, "correcta") is AuthResult.OK
    auth.remove(2)
    assert not auth.is_authenticated(2) and auth.login(2, "correcta") is AuthResult.PENDING


def test_asking_for_access_repeatedly_is_locked(tmp_path):
    auth, _, _ = manager(tmp_path)
    auth.login(1, "correcta")
    results = [auth.login(2, "correcta") for _ in range(MAX_FAILURES + 1)]
    assert results == [AuthResult.PENDING] * MAX_FAILURES + [AuthResult.LOCKED]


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
