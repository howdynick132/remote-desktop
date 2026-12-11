from pathlib import Path


WEB = Path(__file__).resolve().parents[1] / "web"


def test_viewer_has_no_blank_tab_or_iframe_handoff():
    page = (WEB / "desktop.html").read_text(encoding="utf-8")
    script = (WEB / "assets/desktop.js").read_text(encoding="utf-8")

    # The running tab owns the renderer and history-backed cursor choice.
    assert 'id="blank-tab"' not in page
    assert "<iframe" not in page
    assert "about:blank" not in script
    assert "window.open(" not in script
    assert "navigator.keyboard.lock(" in script
