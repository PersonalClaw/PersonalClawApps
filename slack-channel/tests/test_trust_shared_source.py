"""Slack handler observes the same global trust posture as the dashboard
(moved from core tests/test_trust_mode.py)."""

import personalclaw.trust_mode as tm

import pytest

pytestmark = pytest.mark.quick


def test_dashboard_and_slack_share_one_source():
    """Both surfaces observe the same global posture."""
    import slack_runtime.handler as h

    tm.enable_yolo(ttl_secs=1800)
    assert h.is_yolo_mode() is True
    tm.disable_yolo()
    assert h.is_yolo_mode() is False
