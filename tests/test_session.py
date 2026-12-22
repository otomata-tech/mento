import threading

from mento import live


def test_state_is_written_while_others_read_it(session, tmp_path):
    """The icon and the live transcript read state.json while the recorder writes it 5 times a
    second: on Windows, a file open elsewhere cannot be replaced, and the recorder would stop."""
    folder = tmp_path / "rec"
    folder.mkdir()
    session.write(status="recording", folder=str(folder))
    live.write_state(folder, status="running")
    done, errors = threading.Event(), []

    def reader():
        while not done.is_set():
            try:
                assert session.read()["status"] == "recording"
                assert live.read_state(folder)["status"] == "running"
                session.take_command()
            except Exception as e:  # noqa: BLE001 — told by the test
                errors.append(repr(e))
                return

    threads = [threading.Thread(target=reader) for _ in range(3)]
    for t in threads:
        t.start()
    try:
        for _ in range(500):
            session.write(status="recording", folder=str(folder))
            live.write_state(folder, status="running")
            session.send("pause")
    finally:
        done.set()
        for t in threads:
            t.join()
    assert errors == []
