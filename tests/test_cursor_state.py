from pre_vnc.cursor_state import relative_hint


def test_game_relative_hint_is_conservative():
    assert relative_hint(0, True, False)
    assert relative_hint(0, False, True)
    assert not relative_hint(0, False, False)
    assert not relative_hint(1, True, True)  # menu shows cursor
    assert not relative_hint(2, True, True)  # touch suppression is not a game
