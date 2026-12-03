"""验证原生窗口的非激活层级、macOS 分屏策略及 Windows 透明样式恢复。"""

from __future__ import annotations

import ctypes
import sys
from types import SimpleNamespace

import pytest

from onepic_desktop_pet import native_window_policy


def test_windows_translucent_repair_preserves_alpha_and_disables_shadow_once(monkeypatch):
    class User32:
        style = 0x08000088
        def GetWindowLongPtrW(self, _hwnd, _index): return self.style
        GetWindowLongW = GetWindowLongPtrW
        def SetWindowLongPtrW(self, _hwnd, _index, value): self.style = value; return value
        SetWindowLongW = SetWindowLongPtrW
        def SetWindowPos(self, *args): raise AssertionError('level already correct')
    calls = []
    class Setter:
        def __call__(self, hwnd, attribute, value, size):
            calls.append((hwnd, attribute, ctypes.cast(value, ctypes.POINTER(ctypes.c_int)).contents.value))
            return 0
    user32 = User32()
    monkeypatch.setattr(ctypes, 'windll', SimpleNamespace(user32=user32,
        dwmapi=SimpleNamespace(DwmSetWindowAttribute=Setter())), raising=False)
    widget = SimpleNamespace(winId=lambda:123, testAttribute=lambda _attr:True)
    for _ in range(2):
        user32.style &= ~0x00080000  # Simulate an external/native style reset.
        result = native_window_policy.apply_windows_window_policy(widget, topmost=True, qt_stays_on_top=True)
        assert result['native_layered'] and result['qt_translucent']
        assert user32.style & 0x08000000  # NOACTIVATE remains intact.
    assert calls == [(123, 2, 1)]  # DWMWA_NCRENDERING_POLICY = DISABLED


@pytest.mark.parametrize("join_spaces, expected_behavior", [
    (False, 512),
    (True, 1 | 256 | (1 << 18)),
])
def test_macos_policy_uses_safe_pyobjc_window_bridge(monkeypatch, join_spaces, expected_behavior) -> None:
    class FakeWindow:
        def __init__(self) -> None:
            self._level = 0
            self._behavior = 0
            self._style = 0
            self.hides_on_deactivate = None
            self.becomes_key_only = None
            self.order_front_regardless_calls = 0

        def level(self):
            return self._level

        def setLevel_(self, value):
            self._level = int(value)

        def collectionBehavior(self):
            return self._behavior

        def setCollectionBehavior_(self, value):
            self._behavior = int(value)

        def styleMask(self):
            return self._style

        def setStyleMask_(self, value):
            self._style = int(value)

        def setHidesOnDeactivate_(self, value):
            self.hides_on_deactivate = bool(value)

        def setBecomesKeyOnlyIfNeeded_(self, value):
            self.becomes_key_only = bool(value)

        def orderFrontRegardless(self):
            self.order_front_regardless_calls += 1

    native = FakeWindow()
    fake_objc = SimpleNamespace(
        objc_object=lambda **_kwargs: SimpleNamespace(window=lambda: native)
    )
    fake_appkit = SimpleNamespace(
        NSFloatingWindowLevel=3,
        NSNormalWindowLevel=0,
        NSWindowCollectionBehaviorFullScreenNone=512,
        NSWindowCollectionBehaviorCanJoinAllSpaces=1,
        NSWindowCollectionBehaviorFullScreenAuxiliary=256,
        NSWindowCollectionBehaviorCanJoinAllApplications=1 << 18,
        NSWindowStyleMaskNonactivatingPanel=128,
    )
    monkeypatch.setattr(native_window_policy.sys, "platform", "darwin")
    # The window bridge is being tested with a fake native window; the test
    # must not inherit the process-wide Qt offscreen backend selected by the
    # widget tests.
    monkeypatch.setattr(native_window_policy, "_is_headless_qt_backend", lambda: False)
    monkeypatch.setitem(sys.modules, "objc", fake_objc)
    monkeypatch.setitem(sys.modules, "AppKit", fake_appkit)

    result = native_window_policy.apply_macos_window_policy(
        SimpleNamespace(winId=lambda: 123),
        topmost=True,
        qt_stays_on_top=True,
        join_fullscreen_spaces=join_spaces,
    )

    assert result["action"] == "restore_topmost"
    assert result["native_level"] == 3
    assert result["native_topmost"] is True
    assert result["native_collection_behavior"] == expected_behavior
    assert native.hides_on_deactivate is False
    assert native.becomes_key_only is True
    native_widget = SimpleNamespace(winId=lambda: 123)
    native_window_policy.apply_macos_window_policy(
        native_widget, topmost=False, qt_stays_on_top=False, join_fullscreen_spaces=join_spaces,
    )
    assert native._behavior == 512
    assert native._level == 0


def test_macos_watchdog_reasserts_floating_order_without_focus(monkeypatch) -> None:
    class FakeWindow:
        def __init__(self) -> None:
            self._level = 3
            self._behavior = 128
            self._style = 128
            self.order_front_regardless_calls = 0

        def level(self):
            return self._level

        def setLevel_(self, value):
            self._level = int(value)

        def collectionBehavior(self):
            return self._behavior

        def setCollectionBehavior_(self, value):
            self._behavior = int(value)

        def styleMask(self):
            return self._style

        def setStyleMask_(self, value):
            self._style = int(value)

        def setHidesOnDeactivate_(self, _value):
            pass

        def setBecomesKeyOnlyIfNeeded_(self, _value):
            pass

        def orderFrontRegardless(self):
            self.order_front_regardless_calls += 1

    native = FakeWindow()
    monkeypatch.setattr(native_window_policy.sys, "platform", "darwin")
    monkeypatch.setattr(native_window_policy, "_is_headless_qt_backend", lambda: False)
    monkeypatch.setitem(
        sys.modules,
        "objc",
        SimpleNamespace(objc_object=lambda **_kwargs: SimpleNamespace(window=lambda: native)),
    )
    monkeypatch.setitem(
        sys.modules,
        "AppKit",
        SimpleNamespace(
            NSFloatingWindowLevel=3,
            NSNormalWindowLevel=0,
            NSWindowCollectionBehaviorFullScreenNone=128,
            NSWindowStyleMaskNonactivatingPanel=128,
        ),
    )

    result = native_window_policy.apply_macos_window_policy(
        SimpleNamespace(winId=lambda: 321),
        topmost=True,
        qt_stays_on_top=True,
        force_topmost=True,
    )

    assert result["action"] == "reassert_topmost"
    assert native.order_front_regardless_calls == 1


def test_macos_policy_skips_cocoa_bridge_for_headless_qt(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(native_window_policy, "_is_headless_qt_backend", lambda: True)

    result = native_window_policy.apply_macos_window_policy(
        SimpleNamespace(winId=lambda: (_ for _ in ()).throw(AssertionError())),
        topmost=True,
        qt_stays_on_top=True,
    )

    assert result["action"] == "headless_qt_backend"
    assert result["available"] is True


def test_windows_policy_restores_topmost_without_activation(monkeypatch) -> None:
    class FakeUser32:
        def __init__(self) -> None:
            self.style = 0x00000080 | 0x08000000
            self.calls: list[tuple[int, int, tuple[int, ...]]] = []

        def GetWindowLongPtrW(self, _hwnd, _index):
            return self.style

        def GetWindowLongW(self, _hwnd, _index):
            return self.style

        def SetWindowLongPtrW(self, _hwnd, _index, value):
            self.style = int(value)
            return self.style

        def SetWindowLongW(self, _hwnd, _index, value):
            self.style = int(value)
            return self.style

        def SetWindowPos(self, hwnd, insert_after, x, y, width, height, flags):
            self.calls.append((int(hwnd), int(insert_after), (x, y, width, height, flags)))
            if int(insert_after) == -1:
                self.style |= 0x00000008
            else:
                self.style &= ~0x00000008
            return 1

    user32 = FakeUser32()
    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(user32=user32),
        raising=False,
    )

    result = native_window_policy.apply_windows_window_policy(
        SimpleNamespace(winId=lambda: 456),
        topmost=True,
        qt_stays_on_top=True,
    )

    assert result["action"] == "restore_topmost"
    assert result["native_id"] == 456
    assert result["native_topmost"] is True
    assert user32.calls[0][1] == -1
    assert user32.calls[0][2][-1] & 0x0010  # SWP_NOACTIVATE


def test_windows_policy_demotes_when_always_on_top_is_disabled(monkeypatch) -> None:
    class FakeUser32:
        def __init__(self) -> None:
            self.style = 0x00000080 | 0x08000000 | 0x00000008
            self.calls: list[tuple[int, int, tuple[int, ...]]] = []

        def GetWindowLongPtrW(self, _hwnd, _index):
            return self.style

        def GetWindowLongW(self, _hwnd, _index):
            return self.style

        def SetWindowLongPtrW(self, _hwnd, _index, value):
            self.style = int(value)
            return self.style

        def SetWindowLongW(self, _hwnd, _index, value):
            self.style = int(value)
            return self.style

        def SetWindowPos(self, hwnd, insert_after, x, y, width, height, flags):
            self.calls.append((int(hwnd), int(insert_after), (x, y, width, height, flags)))
            self.style &= ~0x00000008
            return 1

    user32 = FakeUser32()
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)

    result = native_window_policy.apply_windows_window_policy(
        SimpleNamespace(winId=lambda: 789),
        topmost=False,
        qt_stays_on_top=False,
    )

    assert result["action"] == "restore_normal_level"
    assert result["native_topmost"] is False
    assert user32.calls[0][1] == -2
    assert user32.calls[0][2][-1] & 0x0010  # SWP_NOACTIVATE


def test_windows_watchdog_reasserts_topmost_without_activation(monkeypatch) -> None:
    """The watchdog repairs z-order even when WS_EX_TOPMOST still looks set."""

    class FakeUser32:
        def __init__(self) -> None:
            self.style = 0x00000080 | 0x08000000 | 0x00000008
            self.calls: list[tuple[int, int, tuple[int, ...]]] = []

        def GetWindowLongPtrW(self, _hwnd, _index):
            return self.style

        def GetWindowLongW(self, _hwnd, _index):
            return self.style

        def SetWindowLongPtrW(self, _hwnd, _index, value):
            self.style = int(value)
            return self.style

        def SetWindowLongW(self, _hwnd, _index, value):
            self.style = int(value)
            return self.style

        def SetWindowPos(self, hwnd, insert_after, x, y, width, height, flags):
            self.calls.append((int(hwnd), int(insert_after), (x, y, width, height, flags)))
            return 1

    user32 = FakeUser32()
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)

    result = native_window_policy.apply_windows_window_policy(
        SimpleNamespace(winId=lambda: 101),
        topmost=True,
        qt_stays_on_top=True,
        force_topmost=True,
    )

    assert result["action"] == "reassert_topmost"
    assert result["native_topmost"] is True
    assert user32.calls[0][1] == -1
    assert user32.calls[0][2][-1] & 0x0010  # SWP_NOACTIVATE


def test_windows_watchdog_recovers_native_hidden_window_only_if_qt_visible(monkeypatch) -> None:
    """修复丢失的原生可见性，不复活 Qt 明确隐藏的窗口。"""
    class User32:
        def __init__(self):
            self.flags = []
        def GetWindowLongW(self, *_args):
            return 0x08000088
        GetWindowLongPtrW = GetWindowLongW
        def SetWindowLongW(self, *_args):
            return 1
        SetWindowLongPtrW = SetWindowLongW
        def IsWindowVisible(self, _hwnd):
            return False
        def SetWindowPos(self, *_args):
            self.flags.append(_args[-1])
            return 1

    user32 = User32()
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)
    for visible in (True, False):
        native_window_policy.apply_windows_window_policy(
            SimpleNamespace(winId=lambda: 101, isVisible=lambda: visible),
            topmost=True, qt_stays_on_top=True, force_topmost=True)
    assert user32.flags[0] & 0x0040 and user32.flags[0] & 0x0010
    assert not user32.flags[1] & 0x0040
