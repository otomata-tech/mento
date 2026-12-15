from mento import context


def test_terms_read_markdown_lines_and_commas():
    text = """# Mission Acme
<!-- not a term -->
- Acme, DSN.
- Marie Dupont
URSSAF, DSN
"""
    assert context.terms(text) == ["Acme", "DSN", "Marie Dupont", "URSSAF"]


def test_freeze_copies_global_then_local(tmp_path, global_mento_md):
    mission, folder = tmp_path / "mission", tmp_path / "rec"
    mission.mkdir()
    folder.mkdir()
    (mission / "MENTO.md").write_text("Acme, Marie Dupont\n", encoding="utf-8")
    assert context.freeze(folder, mission) == [global_mento_md, mission / "MENTO.md"]
    global_mento_md.write_text("Changed\n", encoding="utf-8")  # later edits do not count
    context.inject(folder, "DSN")
    assert context.vocabulary(folder, prompt="Lucie") == "Claude, Oto, Acme, Marie Dupont, DSN, Lucie"


def test_recording_without_frozen_context_uses_the_files_of_now(tmp_path):
    folder = tmp_path / "old"
    folder.mkdir()
    assert context.vocabulary(folder, cwd=tmp_path) == "Claude, Oto"
    assert context.vocabulary(cwd=tmp_path, prompt="DSN") == "Claude, Oto, DSN"


def test_participants_lines_are_names_and_terms():
    text = "Acme\n- Participants : Camille Roux, Jean Martin\nDSN. participant: Lucie"
    assert context.participant_lines(text) == ["Camille Roux", "Jean Martin", "Lucie"]
    assert context.terms(text) == ["Acme", "Camille Roux", "Jean Martin", "DSN", "Lucie"]


def test_participants_declared_then_given_then_from_the_context(tmp_path):
    folder = tmp_path / "rec"
    folder.mkdir()
    (folder / "MENTO.md").write_text("Acme\nParticipants : Jean Martin\n", encoding="utf-8")
    context.declare(folder, ["Camille Roux", "camille roux"])
    context.inject(folder, "DSN\nParticipants : Lucie, Jean Martin")
    assert context.declared(folder) == ["Camille Roux"]
    assert context.participants(folder, names=["Paul"]) == ["Camille Roux", "Paul", "Jean Martin", "Lucie"]
    assert context.vocabulary(folder) == "Acme, Jean Martin, Camille Roux, DSN, Lucie"


def test_names_from_the_command_line():
    assert context.parse_names(["Camille Roux, Jean Martin", "Lucie", "jean martin"]) == [
        "Camille Roux", "Jean Martin", "Lucie"]
    assert context.parse_names(None) == []
