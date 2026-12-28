"""Contrôle du partage de l'historique entre les pages."""
from types import SimpleNamespace
from unittest.mock import Mock

from banc.ui import context


def test_library_cache_invalidation(monkeypatch, tmp_path):
    monkeypatch.setattr(context, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(context, "load_config", context.Config)
    read = Mock(side_effect=[[SimpleNamespace(simulated=True)], [SimpleNamespace(simulated=False)]])
    monkeypatch.setattr(context.storage, "list_library", read)
    ctx = context.AppContext()
    assert not ctx.has_real_run()
    ctx.library_runs().clear()
    assert len(ctx.library_runs()) == 1
    assert read.call_count == 1
    ctx.library_changed.emit()
    assert ctx.has_real_run()
    assert read.call_count == 2


def test_library_read_error_retries(monkeypatch, tmp_path):
    monkeypatch.setattr(context, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(context, "load_config", context.Config)
    read = Mock(side_effect=[OSError("indisponible"), [SimpleNamespace(simulated=False)]])
    monkeypatch.setattr(context.storage, "list_library", read)
    ctx = context.AppContext()
    assert ctx.library_runs() == []
    assert ctx.has_real_run()
