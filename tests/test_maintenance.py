from contextlib import contextmanager
from types import SimpleNamespace

from backend.app import maintenance


def test_login_rate_limit_maintenance_uses_one_committing_transaction(
    monkeypatch, capsys
):
    db = object()
    calls = {}

    @contextmanager
    def begin():
        calls["transaction"] = "started"
        yield db
        calls["transaction"] = "committed"

    monkeypatch.setattr(maintenance, "SessionLocal", SimpleNamespace(begin=begin))

    def cleanup(received_db, *, batch_size):
        calls["cleanup"] = (received_db, batch_size)
        return 12

    monkeypatch.setattr(
        maintenance, "cleanup_expired_login_rate_limits", cleanup
    )

    result = maintenance.main(["cleanup-login-rate-limits", "--batch-size", "25"])

    assert result == 0
    assert calls == {
        "transaction": "committed",
        "cleanup": (db, 25),
    }
    assert capsys.readouterr().out == "Deleted 12 expired login rate-limit records.\n"


def test_login_rate_limit_maintenance_hides_database_errors(
    monkeypatch, capsys, caplog
):
    @contextmanager
    def begin():
        raise RuntimeError("postgres://assistant:secret@db.internal")
        yield  # pragma: no cover

    monkeypatch.setattr(maintenance, "SessionLocal", SimpleNamespace(begin=begin))

    result = maintenance.main(["cleanup-login-rate-limits"])

    captured = capsys.readouterr()
    assert result == 1
    assert captured.err == "Login rate-limit cleanup failed.\n"
    assert "secret" not in captured.err
    assert "db.internal" not in caplog.text
    assert any(
        getattr(record, "exception_type", None) == "RuntimeError"
        for record in caplog.records
    )
