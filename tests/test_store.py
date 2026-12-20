from gemini_mesh.store import Store, PENDING, MANUAL, SENT
from conftest import message


def test_chain(cfg):
    s = Store(cfg)
    assert s.enqueue_message(message(), "a")
    assert not s.enqueue_message(message(), "b")
    s.change("m", PENDING, "DELIVERING")
    s.change("m", ("DELIVERING",), SENT)
    s.enqueue_message(message("r", reply_to="m", to="Z", **{"from":"A1"}), "b")
    assert s.get("m")["status"] == "REPLIED"
    assert s.get("r")["hop_count"] == 1
    s.change("r", PENDING, "DELIVERING")
    s.db.close()
    s = Store(cfg)
    s.recover_on_startup()
    assert s.get("r")["status"] == MANUAL
    s.db.close()


def test_offline(cfg):
    s = Store(cfg)
    s.enqueue_message(message(), "a")
    for _ in range(10):
        assert s.change("m", PENDING, "DEFERRED_OFFLINE")
    assert s.get("m")["attempt_count"] == 0
    s.db.close()
