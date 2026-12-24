import order_fsm


def test_default_journal_path_uses_state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("QTA_STATE_DIR", str(tmp_path / "s"))
    p = order_fsm.default_journal_path()
    assert p.parent == tmp_path / "s" and p.parent.is_dir()
    with order_fsm.OrderJournal(p):
        pass
    assert p.exists()
