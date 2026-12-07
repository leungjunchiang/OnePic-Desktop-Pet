"""今日累计胶囊、跨设备时钟偏差、分屏、最小化恢复及双平台置顶。"""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QRect, Qt

from onepic_desktop_pet.time_service import BEIJING_TIMEZONE
from test_window import _create_window


@pytest.fixture
def pet(monkeypatch):
    monkeypatch.setattr("onepic_desktop_pet.window.detect_quiet_mode",
                        lambda: SimpleNamespace(blocked=False))
    monkeypatch.setattr("onepic_desktop_pet.window.active_window_display_mode",
                        lambda *_args, **_kwargs: "normal")
    app, window = _create_window()
    try:
        yield app, window
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def render(window, status, seconds=3 * 3600 + 21 * 60 + 8):
    window._update_work_duration_bubble(SimpleNamespace(status=status), display_seconds=seconds)


def test_idle_daily_total_is_rendered_without_paused_state(pet):
    _, window = pet
    render(window, "focus")
    render(window, "rest")
    bubble = window.work_duration_bubble
    assert bubble.isVisible() and "已暂停" in bubble.text()
    render(window, "idle")
    assert bubble.isVisible()
    assert bubble.text() == "今日已工作 3:21:08"
    assert not bubble.property("paused")
    assert bubble.toolTip() == "今日累计工作时间"
    assert bubble.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert bubble.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus


def test_finish_real_session_keeps_daily_total(pet):
    _, window = pet
    window.focus_session.start()
    window._update_work_duration_bubble(display_seconds=180)
    window.focus_session.pause()
    window._update_work_duration_bubble(display_seconds=180)
    assert "已暂停" in window.work_duration_bubble.text()
    window.focus_session.finish()
    window._update_work_duration_bubble(display_seconds=180)
    assert window.focus_session.snapshot(include_projection=False).status == "idle"
    assert window.work_duration_bubble.isVisible()
    assert window.work_duration_bubble.text() == "今日已工作 03:00"


def test_delayed_clock_refresh_preserves_elapsed_seconds(pet, monkeypatch):
    _, window = pet
    clock = [0.0]
    start = window.work_timer._now().replace(hour=10, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(window.work_timer, "_now", lambda: start + timedelta(seconds=clock[0]))
    monkeypatch.setattr(window.work_timer, "_monotonic", lambda: clock[0])
    window.work_timer.start()
    for second in (18, 19, 21, 22):
        clock[0] = 3600 + 35 * 60 + second
        window._work_timer_tick_impl()
        assert window.work_duration_bubble.text() == f"今日已工作 1:35:{second:02d}"
        assert window.work_timer.today_seconds() == int(clock[0])


def test_signed_in_clock_keeps_ticking_with_a_future_synced_segment(pet, monkeypatch):
    _, window = pet
    start = datetime(2026, 12, 7, 20, 24, tzinfo=BEIJING_TIMEZONE)
    clock = [0.0]
    now = lambda: start + timedelta(seconds=clock[0])
    monkeypatch.setattr(window.work_timer, "_now", now)
    monkeypatch.setattr(window.work_timer, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(window.focus_analytics, "_now", now)
    monkeypatch.setattr(window, "_current_social_user_id", lambda: "account")
    monkeypatch.setattr(window, "_queue_buddy_work_transition", lambda *_args: None)
    window._active_focus_account_id = "account"
    window.focus_analytics.set_device_id("local")

    baseline = 8 * 3600 + 17 * 60 + 55
    history = {
        "user_id": "account", "device_id": "remote", "session_id": "earlier",
        "segment_id": "earlier", "start_at": (start - timedelta(seconds=baseline)).isoformat(),
        "end_at": start.isoformat(),
    }
    ahead = {
        "user_id": "account", "device_id": "remote", "session_id": "ahead",
        "segment_id": "ahead", "start_at": (start + timedelta(hours=2)).isoformat(),
        "end_at": (start + timedelta(hours=2, minutes=10)).isoformat(),
    }
    assert window._refresh_cross_device_today_display({"_focus_segments": [history]})
    window.work_timer.start()
    assert window.focus_analytics.merge_remote_segments([ahead])
    window._invalidate_focus_projection()
    synced = window._refresh_cross_device_today_display({"_focus_segments": [ahead]})

    for second, display in ((1, "8:17:56"), (2, "8:17:57"), (5, "8:18:00")):
        clock[0] = second
        window._work_timer_tick_impl()
        assert window.work_duration_bubble.text() == f"今日已工作 {display}"
        assert window.work_timer.today_seconds() == second
    assert synced

    window.pause_work_timer()
    clock[0] += 20
    window._work_timer_tick_impl()
    assert "8:18:00" in window.work_duration_bubble.text()
    assert "已暂停" in window.work_duration_bubble.text()


def test_reenable_after_paused_hidden_pill_clears_old_paused_style(pet):
    _, window = pet
    render(window, "rest")
    window.settings.show_work_duration = False
    render(window, "rest")
    assert not window.work_duration_bubble.isVisible()
    window.settings.show_work_duration = True
    render(window, "idle", 0)
    assert window.work_duration_bubble.isVisible()
    assert window.work_duration_bubble.text() == "今日已工作 00:00"
    assert not window.work_duration_bubble.property("paused")
    assert window.work_duration_bubble.surface_fill.name() == "#f6fbfb"


@pytest.mark.parametrize("mode", ["manual", "fullscreen"])
def test_idle_daily_total_obeys_suppression_and_restores(pet, monkeypatch, mode):
    app, window = pet
    render(window, "idle")
    assert window.work_duration_bubble.isVisible()
    if mode == "manual":
        window.hide_pet()
    else:
        monkeypatch.setattr("onepic_desktop_pet.window.active_window_display_mode",
                            lambda *_args, **_kwargs: "fullscreen")
        window._sync_fullscreen_visibility()
    render(window, "idle")
    app.processEvents()
    assert not window.work_duration_bubble.isVisible()
    monkeypatch.setattr("onepic_desktop_pet.window.active_window_display_mode",
                        lambda *_args, **_kwargs: "normal")
    if mode == "manual":
        window.show_pet()
    else:
        window._sync_fullscreen_visibility()
    render(window, "idle")
    assert window.work_duration_bubble.isVisible()
    assert "已暂停" not in window.work_duration_bubble.text()


def test_show_requested_during_fullscreen_restores_both(pet, monkeypatch):
    app, window = pet
    window.hide_pet()
    mode = ["fullscreen"]
    monkeypatch.setattr(window, "_foreground_display_mode", lambda: mode[0])
    window.show_pet()
    assert window._fullscreen_hidden and not window.isVisible()
    mode[0] = "normal"
    window._sync_fullscreen_visibility()
    app.processEvents()
    assert window.isVisible() and window.work_duration_bubble.isVisible()


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_watchdog_repairs_both_surfaces_without_activation(pet, monkeypatch, platform):
    _, window = pet
    calls = []
    monkeypatch.setattr("onepic_desktop_pet.window.apply_native_window_policy",
                        lambda widget, **kw: calls.append((widget, kw)) or {})
    with monkeypatch.context() as scoped:
        scoped.setattr("onepic_desktop_pet.window.sys.platform", platform)
        window._topmost_watchdog_tick()
    repairs = {widget: args for widget, args in calls}
    assert repairs[window]["force_topmost"]
    assert repairs[window.work_duration_bubble]["force_topmost"]


def test_watchdog_recovers_hidden_clock(pet):
    _, window = pet
    window.work_duration_bubble.hide()
    window._topmost_watchdog_tick()
    assert window.isVisible() and window.work_duration_bubble.isVisible()


def test_macos_pet_and_clock_join_split_view_during_quiet_mode(pet, monkeypatch):
    _, window = pet
    monkeypatch.setattr("onepic_desktop_pet.window.sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr("onepic_desktop_pet.window.detect_quiet_mode",
                        lambda: SimpleNamespace(blocked=True, reason="会议中"))
    window.speech_bubble.show()
    calls = []
    monkeypatch.setattr("onepic_desktop_pet.window.apply_native_window_policy",
                        lambda widget, **kw: calls.append((widget, kw)) or {})

    window._ensure_on_top(event="ApplicationDeactivateSettled")

    assert [widget for widget, _ in calls] == [window, window.work_duration_bubble]
    assert all(options["join_fullscreen_spaces"] and options["force_topmost"] for _, options in calls)


def test_screen_removal_repositions_pet_and_clock(pet, monkeypatch):
    app, window = pet
    display = QRect(0, 0, 800, 540)
    window.move(-2800, 200)
    monkeypatch.setattr(window, "_screen_geometry", lambda: display)
    window._on_screen_topology_changed()
    app.processEvents()
    assert display.contains(window.frameGeometry())
    assert display.contains(window.work_duration_bubble.frameGeometry())
    assert window.isVisible() and window.work_duration_bubble.isVisible()


def test_minimized_pet_keeps_clock_hidden_until_show_request(pet):
    app, window = pet
    window.showMinimized()
    app.processEvents()
    window._update_work_duration_bubble(display_seconds=30)
    assert window.isMinimized() and not window.work_duration_bubble.isVisible()
    assert not window.topmost_timer.isActive()

    window.show_pet()
    app.processEvents()
    assert window.isVisible() and not window.isMinimized()
    assert window.work_duration_bubble.isVisible() and window.topmost_timer.isActive()


def test_coaching_badge_falls_back_to_pet_and_rejoins_visible_daily_pill(pet, monkeypatch):
    _, window = pet
    engine = SimpleNamespace(store=SimpleNamespace(coaching_cases=[]))
    monkeypatch.setattr(window, "_ensure_discipline_engine", lambda: engine)
    monkeypatch.setattr(window, "_discipline_progress_seconds", lambda: (100, 100))
    monkeypatch.setattr("onepic_desktop_pet.coaching.projection", lambda *_args: {
        "card": None, "badge": {"id": "late", "badge_text": "今天迟到了 · 再认真一会"}})
    render(window, "idle")
    window._refresh_desktop_coaching(engine)
    badge = window._coaching_surfaces["badge"]
    bubble = window.work_duration_bubble
    assert badge.isVisible()
    assert badge.y() == bubble.y()
    assert badge.height() == bubble.height()
    # Turn off only the daily total, then poison the hidden widget's position.
    window.settings.show_work_duration = False
    bubble.move(-5000, -5000)
    render(window, "idle")
    assert not bubble.isVisible() and badge.isVisible()
    area = window._screen_geometry()
    expected_y = min(max(window.y() + window.height() + 5, area.top()),
                     area.bottom() - badge.height() + 1)
    assert badge.y() == expected_y
    assert badge.x() >= area.left()
    window.settings.show_work_duration = True
    render(window, "idle")
    assert bubble.isVisible() and badge.isVisible()
    assert badge.y() == bubble.y()
    assert badge.x() == max(area.left(), bubble.x() - badge.width() - 6)
    window.hide_pet()
    render(window, "idle")
    assert not bubble.isVisible() and not badge.isVisible()
