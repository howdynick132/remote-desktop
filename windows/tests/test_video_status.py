import json

import pytest

from pre_vnc.streaming import StreamingController
from pre_vnc.video_status import ASSETS, ISSUES, diagnose, installation_issue


def write(root, path, content=""):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


@pytest.mark.parametrize("settings,expected", [
    (None, "stream_unconfigured"),
    ('{"enabled":false}', "stream_off"),
    ('{"enabled":true}', "sunshine_missing"),
    ('{"enabled":"true"}', "stream_config"),
    ("broken", "stream_config"),
])
async def test_incomplete_streaming_configuration_keeps_recovery_available(tmp_path, settings, expected):
    if settings is not None:
        write(tmp_path, "config/streaming.json", settings)
    controller = StreamingController(tmp_path)
    await controller.start()
    try:
        state = controller.public_state()
        assert not state["enabled"] and state["video_issue"] == ISSUES[expected]
        assert installation_issue(tmp_path) == expected
    finally:
        await controller.close()


@pytest.mark.parametrize("secret", ["{}", "null", '{"agent_token":"invalid\nheader"}'])
async def test_engine_credentials_do_not_crash_gateway_or_leak(tmp_path, secret):
    write(tmp_path, "config/streaming.json", '\ufeff{"enabled":true}')
    for paths in ASSETS.values():
        for path in paths:
            write(tmp_path, path)
    for file in ("sunshine.conf", "moonlight-config.json", "moonlight-data.json", "sunshine-apps.json"):
        write(tmp_path, "logs/runtime/" + file)
    write(tmp_path, "logs/runtime/engine-secrets.json", secret)
    controller = StreamingController(tmp_path)
    await controller.start()
    try:
        assert controller.public_state()["video_issue"] == ISSUES["stream_secrets"]
        assert not controller.enabled and controller.client is None
    finally:
        await controller.close()


@pytest.mark.parametrize("task", ["Ready", "Needs repair"])
def test_diagnose_emits_classifications_without_settings_or_log_content(tmp_path, monkeypatch, task):
    write(tmp_path, "project.json", json.dumps({"version": "0.5.16"}))
    write(tmp_path, "config/streaming.json", '{"enabled":true}')
    write(tmp_path, "logs/runtime/engine-secrets.json", "fixture-private-secret")
    write(tmp_path, "logs/gateway-update.log", """
ERROR Authorization: Bearer fixture-private-secret https://host.invalid/private/
WARNING Video issue: vnc_auth
WARNING Video issue: fast_no_frame
""")
    write(tmp_path, "logs/sunshine.log", "Fatal: Unable to find display or encoder during startup.")
    monkeypatch.setattr("pre_vnc.video_status.windows_state", lambda root: {
        "gpu": ["10DE:2C05", "fixture-private-secret"], "task": task, "service": "Running",
    })
    report = diagnose(tmp_path)
    assert "0.5.16" in report and "NVIDIA 10DE:2C05" in report
    assert f"Console agent task: {task}" in report and "UltraVNC service: Running" in report
    assert all(ISSUES[code] in report for code in ("vnc_auth", "fast_no_frame", "capture_or_encoder"))
    assert "fixture-private-secret" not in report and "https://" not in report


def test_status_excludes_video_issues_from_before_this_bridge_started(tmp_path):
    from datetime import datetime, timedelta
    from pre_vnc.video_status import recent_issues

    now = datetime.now()
    before = (now - timedelta(minutes=10)).isoformat(sep=' ', timespec='milliseconds')
    after = now.isoformat(sep=' ', timespec='milliseconds')
    write(tmp_path, 'logs/gateway-update.log',
          f'{before} WARNING Video issue: agent_unavailable\n{after} WARNING Video issue: desktop_locked\n')

    assert recent_issues(tmp_path, since=(now - timedelta(seconds=30)).isoformat()) == [ISSUES['desktop_locked']]
