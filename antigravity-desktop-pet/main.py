from __future__ import annotations

import random
import sys
import time
from typing import Optional

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QCursor, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMenu,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from pet_config import APP_DIR, ASSETS_DIR, discover_skins, load_config, save_config
from quota_monitor import QuotaBucket, QuotaMonitor, QuotaSnapshot
from quota_panel import QuotaDetailPanel, quota_color
from session_monitor import AntigravitySessionMonitor, SessionSnapshot
from sprite_loader import ACTIONS, SpriteSheetLoader


class DesktopPetWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.cfg = load_config()
        self.loader = SpriteSheetLoader(ASSETS_DIR)
        self.frames = self.loader.get_frames(self.cfg["skin"], float(self.cfg["scale"]))

        self.current_action = "waving"
        self.frame_idx = 0
        self.override_action: Optional[str] = "waving"
        self.override_until: float = time.time() + 1.8

        self._drag_origin: Optional[QPoint] = None
        self._window_origin: Optional[QPoint] = None
        self._dragging = False

        self._wander_dir = 0  # -1 left, +1 right, 0 idle
        self._wander_ticks = 0
        self._last_low_alert_ts = 0.0

        self._setup_window()
        self._setup_ui()
        self._setup_timers()
        self._setup_tray()
        self._setup_monitor()
        self._restore_position()

    def _setup_window(self) -> None:
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if self.cfg.get("always_on_top", True):
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(2)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.sprite_lbl = QLabel()
        self.sprite_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sprite_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.sprite_lbl)

        self.mini_bar = QLabel("⚡ 检测中...")
        self.mini_bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.mini_bar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.mini_bar.setVisible(bool(self.cfg.get("show_mini_bar", True)))
        self._style_mini_bar("#94A3B8")
        layout.addWidget(self.mini_bar, alignment=Qt.AlignmentFlag.AlignHCenter)

        self.panel = QuotaDetailPanel()
        self.panel.refresh_requested.connect(self._manual_refresh)
        self.panel.demo_requested.connect(lambda: self._set_demo("normal"))
        self.panel.copy_bridge_requested.connect(self._copy_bridge_command)

        self._render_current_frame()
        self.adjustSize()

    def _style_mini_bar(self, accent: str) -> None:
        self.mini_bar.setStyleSheet(
            f"color: {accent}; background: rgba(15, 23, 42, 215); "
            f"border: 1px solid {accent}; border-radius: 9px; "
            "padding: 2px 9px; font-size: 11px; font-weight: 700; "
            "font-family: 'Microsoft YaHei UI', 'Consolas';"
        )

    def _setup_timers(self) -> None:
        self.anim_timer = QTimer(self)
        self.anim_timer.setSingleShot(True)
        self.anim_timer.timeout.connect(self._next_frame)
        self.anim_timer.start(140)

        self.wander_timer = QTimer(self)
        self.wander_timer.setInterval(65)
        self.wander_timer.timeout.connect(self._wander_step)
        self.wander_timer.start()

        self.ai_timer = QTimer(self)
        self.ai_timer.setInterval(14000)
        self.ai_timer.timeout.connect(self._maybe_start_wander)
        self.ai_timer.start()

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(self)
        first_frame = self.frames["idle"][0]
        self.tray.setIcon(QIcon(first_frame))
        self.tray.setToolTip("Antigravity 额度 & 进程桌宠")
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.setContextMenu(self._build_menu())
        self.tray.show()

    def _setup_monitor(self) -> None:
        self.session_monitor = AntigravitySessionMonitor(poll_ms=1500, parent=self)
        self.session_monitor.session_updated.connect(self._on_session)
        self.session_monitor.start()

        self.monitor = QuotaMonitor(self.cfg, self)
        self.monitor.snapshot_updated.connect(self._on_snapshot)
        self.monitor.start()

    def _selected_bucket(self, snap: Optional[QuotaSnapshot] = None) -> Optional[QuotaBucket]:
        target_snap = snap or self.monitor.latest
        mode = str(self.cfg.get("quota_display_mode", "active_5h"))
        sess = self.session_monitor.latest
        active_group = sess.quota_group if sess.ok else None
        return target_snap.select_bucket(mode=mode, active_group=active_group)

    def _restore_position(self) -> None:
        pos = self.cfg.get("window_pos")
        screen = QApplication.primaryScreen().availableGeometry()
        if isinstance(pos, list) and len(pos) == 2:
            x = max(screen.left(), min(screen.right() - self.width(), int(pos[0])))
            y = max(screen.top(), min(screen.bottom() - self.height(), int(pos[1])))
            self.move(x, y)
        else:
            self.move(screen.right() - self.width() - 48, screen.bottom() - self.height() - 28)

    def _save_position(self) -> None:
        self.cfg["window_pos"] = [self.x(), self.y()]
        save_config(self.cfg)

    def _desired_base_action(self) -> str:
        if self._wander_dir > 0:
            return "running-right"
        if self._wander_dir < 0:
            return "running-left"

        snap = self.monitor.latest
        state = (snap.agent_state or "idle").lower()
        if state in ("working", "tool_use"):
            return "running"
        if state == "reviewing":
            return "review"
        if state in ("initializing", "authenticating"):
            return "waiting"
        if state == "error":
            return "failed"

        if self.monitor.demo_mode is None and self.session_monitor.latest.ok:
            sc = self.session_monitor.latest.status_code
            if sc == "running":
                return "running"
            if sc == "thinking":
                return "review"
            if sc == "waiting":
                return "waiting"
            if sc == "error":
                return "failed"

        active_bucket = self._selected_bucket(snap)
        active_frac = active_bucket.remaining_fraction if active_bucket else snap.min_fraction
        warn_th = float(self.cfg.get("warn_threshold", 0.20))
        if active_frac is not None and active_frac <= warn_th:
            return "failed"
        return "idle"

    def _active_action(self) -> str:
        if self.override_action and time.time() < self.override_until:
            return self.override_action
        self.override_action = None
        return self._desired_base_action()

    def _trigger_override(self, action: str, duration_sec: float = 1.6) -> None:
        self.override_action = action
        self.override_until = time.time() + duration_sec
        self._wander_dir = 0
        self.current_action = action
        self.frame_idx = 0
        self._render_current_frame()

    def _render_current_frame(self) -> None:
        action = self._active_action()
        if action != self.current_action:
            self.current_action = action
            self.frame_idx = 0

        pixmaps = self.frames.get(self.current_action) or self.frames["idle"]
        self.frame_idx %= len(pixmaps)
        self.sprite_lbl.setPixmap(pixmaps[self.frame_idx])

    def _next_frame(self) -> None:
        action = self._active_action()
        if action != self.current_action:
            self.current_action = action
            self.frame_idx = 0
        else:
            pixmaps = self.frames.get(self.current_action) or self.frames["idle"]
            self.frame_idx = (self.frame_idx + 1) % len(pixmaps)

        self._render_current_frame()
        spec = ACTIONS.get(self.current_action, ACTIONS["idle"])
        base_delay = spec.delays_ms[self.frame_idx % len(spec.delays_ms)]
        speed = max(0.25, float(self.cfg.get("anim_speed", 0.65)))
        delay = max(60, round(base_delay / speed))
        self.anim_timer.start(delay)

    def _maybe_start_wander(self) -> None:
        if not self.cfg.get("wander_enabled", True):
            return
        if self._dragging or self.override_action or self._wander_dir != 0:
            return
        if self._desired_base_action() != "idle":
            return
        if random.random() < 0.30:
            self._wander_dir = random.choice([-1, 1])
            self._wander_ticks = random.randint(25, 55)

    def _wander_step(self) -> None:
        if self._wander_dir == 0 or self._dragging:
            return
        if self._wander_ticks <= 0:
            self._wander_dir = 0
            return

        screen = QApplication.primaryScreen().availableGeometry()
        speed = max(0.25, float(self.cfg.get("anim_speed", 0.65)))
        step_px = max(1, round(2 * speed))
        new_x = self.x() + self._wander_dir * step_px
        if new_x <= screen.left() + 8:
            self._wander_dir = 1
            new_x = screen.left() + 8
        elif new_x + self.width() >= screen.right() - 8:
            self._wander_dir = -1
            new_x = screen.right() - self.width() - 8

        self.move(new_x, self.y())
        self._wander_ticks -= 1
        if self.panel.isVisible():
            self._reposition_panel()

    def _on_snapshot(self, snap: QuotaSnapshot) -> None:
        self._refresh_display(check_alert=True)
        self.tray.setContextMenu(self._build_menu())

    def _on_session(self, sess: SessionSnapshot) -> None:
        self._refresh_display(check_alert=False)

    def _refresh_display(self, check_alert: bool = False) -> None:
        snap = self.monitor.latest
        sess = self.session_monitor.latest
        bucket = self._selected_bucket(snap)

        self.panel.update_session(sess)
        self.panel.update_snapshot(snap, selected_bucket=bucket)
        if self.panel.isVisible():
            self._reposition_panel()

        old_center_x = self.x() + self.width() // 2

        if bucket is not None:
            pct = max(0, min(100, round(bucket.remaining_fraction * 100)))
            color = quota_color(bucket.remaining_fraction)
            prefix = "✨" if snap.source == "demo" else "⚡"
            if sess.ok and sess.status_code in ("running", "thinking"):
                self.mini_bar.setText(f"{prefix} {pct}% · {sess.status_label}")
            else:
                self.mini_bar.setText(f"{prefix} {bucket.short_label} {pct}%")
            self._style_mini_bar(color)

            tip = f"Antigravity · {bucket.name} {pct}%"
            if sess.ok:
                tip += f"\n对话：{sess.title}（{sess.status_label}）"
            self.tray.setToolTip(tip)

            warn_th = float(self.cfg.get("warn_threshold", 0.20))
            if (
                check_alert
                and bucket.remaining_fraction <= warn_th
                and time.time() - self._last_low_alert_ts > 900
            ):
                self._last_low_alert_ts = time.time()
                self.tray.showMessage(
                    "Antigravity 额度提醒",
                    f"当前使用的「{bucket.name}」仅剩 {pct}%，注意切换模型或等待重置。",
                    QSystemTrayIcon.MessageIcon.Warning,
                    5000,
                )
        else:
            if sess.ok and sess.status_code in ("running", "thinking"):
                self.mini_bar.setText(f"● {sess.status_label}")
                self._style_mini_bar("#5FE3C0")
            else:
                self.mini_bar.setText("agy 未连接")
                self._style_mini_bar("#FBBF24")
            tip = "Antigravity 桌宠 · 未检测到 agy CLI（点击查看详情）"
            if sess.ok:
                tip = f"Antigravity · {sess.title}（{sess.status_label}）"
            self.tray.setToolTip(tip)

        self.adjustSize()
        new_x = old_center_x - self.width() // 2
        screen = QApplication.primaryScreen().availableGeometry()
        new_x = max(screen.left(), min(screen.right() - self.width(), new_x))
        if abs(new_x - self.x()) > 1:
            self.move(new_x, self.y())

    def _manual_refresh(self) -> None:
        self._trigger_override("waiting", 1.4)
        self.monitor.refresh_now()

    def _set_demo(self, preset: Optional[str]) -> None:
        self.monitor.set_demo_preset(preset)
        if preset == "full":
            self._trigger_override("jumping", 1.8)
        elif preset in ("low", "empty"):
            self._wander_dir = 0
        elif preset is None:
            self._trigger_override("waving", 1.4)

    def _copy_bridge_command(self) -> None:
        script = str(APP_DIR / "statusline_bridge.py")
        cmd = f"/statusline python {script}"
        QApplication.clipboard().setText(cmd)
        self.tray.showMessage(
            "已复制 /statusline 命令",
            f"在 agy CLI 中粘贴即可实时联动：\n{cmd}",
            QSystemTrayIcon.MessageIcon.Information,
            4500,
        )

    def _reposition_panel(self) -> None:
        screen = QApplication.primaryScreen().availableGeometry()
        pw = self.panel.width()
        ph = self.panel.sizeHint().height()
        px = self.x() + (self.width() - pw) // 2
        py = self.y() - ph - 10
        if py < screen.top() + 8:
            py = self.y() + self.height() + 8
        px = max(screen.left() + 8, min(screen.right() - pw - 8, px))
        self.panel.move(px, py)

    def _toggle_panel(self) -> None:
        if self.panel.isVisible():
            self.panel.hide()
        else:
            self.session_monitor.poll_now()
            self.panel.update_session(self.session_monitor.latest)
            self.panel.update_snapshot(self.monitor.latest, selected_bucket=self._selected_bucket())
            self._reposition_panel()
            self.panel.show()
            self.panel.raise_()

    def _set_quota_mode(self, mode: str) -> None:
        self.cfg["quota_display_mode"] = mode
        save_config(self.cfg)
        self._refresh_display(check_alert=False)
        self.tray.setContextMenu(self._build_menu())

    def _set_skin(self, skin: str) -> None:
        self.cfg["skin"] = skin
        save_config(self.cfg)
        self.frames = self.loader.get_frames(skin, float(self.cfg["scale"]))
        self.tray.setIcon(QIcon(self.frames["idle"][0]))
        self._trigger_override("waving", 1.4)
        self.tray.setContextMenu(self._build_menu())

    def _set_scale(self, scale: float) -> None:
        self.cfg["scale"] = scale
        save_config(self.cfg)
        self.frames = self.loader.get_frames(self.cfg["skin"], scale)
        self._render_current_frame()
        self.adjustSize()
        self.tray.setContextMenu(self._build_menu())

    def _set_anim_speed(self, speed: float) -> None:
        self.cfg["anim_speed"] = speed
        save_config(self.cfg)
        self.tray.setContextMenu(self._build_menu())

    def _toggle_cfg(self, key: str, value: bool) -> None:
        self.cfg[key] = value
        save_config(self.cfg)
        if key == "show_mini_bar":
            self.mini_bar.setVisible(value)
            self.adjustSize()
        elif key == "wander_enabled" and not value:
            self._wander_dir = 0
        elif key == "always_on_top":
            pos = self.pos()
            self._setup_window()
            self.move(pos)
            self.show()

    def _build_menu(self) -> QMenu:
        menu = QMenu()
        menu.setStyleSheet(
            "QMenu { background: #141926; color: #E2E8F0; border: 1px solid #334155; "
            "border-radius: 8px; padding: 6px; font-family: 'Microsoft YaHei UI'; font-size: 12px; }"
            "QMenu::item { padding: 6px 18px; border-radius: 5px; }"
            "QMenu::item:selected { background: #2563EB; color: #FFFFFF; }"
            "QMenu::separator { height: 1px; background: #334155; margin: 4px 8px; }"
        )

        act_panel = menu.addAction("📊 显示 / 隐藏额度面板")
        act_panel.triggered.connect(self._toggle_panel)

        act_refresh = menu.addAction("🔄 立即刷新额度")
        act_refresh.triggered.connect(self._manual_refresh)

        tier_menu = menu.addMenu("🎯 额度显示档位")
        tier_group = QActionGroup(tier_menu)
        cur_mode = str(self.cfg.get("quota_display_mode", "active_5h"))
        for mode_id, label in (
            ("active_5h", "跟随当前模型 · 5小时额度（推荐）"),
            ("active_weekly", "跟随当前模型 · 每周额度"),
            ("active_min", "跟随当前模型 · 组内最低"),
            ("min", "全部档位最低值"),
        ):
            act = QAction(label, tier_menu, checkable=True)
            act.setChecked(cur_mode == mode_id)
            act.triggered.connect(lambda checked, m=mode_id: self._set_quota_mode(m))
            tier_group.addAction(act)
            tier_menu.addAction(act)

        monitor = getattr(self, "monitor", None)
        if monitor is not None and monitor.latest.buckets:
            tier_menu.addSeparator()
            for b in monitor.latest.buckets:
                b_key = f"bucket:{b.bucket_id or b.name}"
                pct = max(0, min(100, round(b.remaining_fraction * 100)))
                act = QAction(f"固定：{b.name} ({pct}%)", tier_menu, checkable=True)
                act.setChecked(cur_mode == b_key)
                act.triggered.connect(lambda checked, m=b_key: self._set_quota_mode(m))
                tier_group.addAction(act)
                tier_menu.addAction(act)

        menu.addSeparator()

        skin_menu = menu.addMenu("👗 切换桌宠皮肤")
        skin_group = QActionGroup(skin_menu)
        for skin_id, label in discover_skins().items():
            act = QAction(label, skin_menu, checkable=True)
            act.setChecked(self.cfg.get("skin") == skin_id)
            act.triggered.connect(lambda checked, s=skin_id: self._set_skin(s))
            skin_group.addAction(act)
            skin_menu.addAction(act)

        scale_menu = menu.addMenu("🔍 桌宠大小")
        scale_group = QActionGroup(scale_menu)
        for sc in (0.5, 0.75, 1.0, 1.25):
            act = QAction(f"{int(sc * 100)}%", scale_menu, checkable=True)
            act.setChecked(abs(float(self.cfg.get("scale", 0.75)) - sc) < 0.01)
            act.triggered.connect(lambda checked, v=sc: self._set_scale(v))
            scale_group.addAction(act)
            scale_menu.addAction(act)

        speed_menu = menu.addMenu("🐢 动作与走路速度")
        speed_group = QActionGroup(speed_menu)
        for sp, label in (
            (0.45, "极慢惬意 (0.45x)"),
            (0.65, "舒缓默认 (0.65x)"),
            (0.85, "轻快 (0.85x)"),
            (1.10, "活力原速 (1.10x)"),
        ):
            act = QAction(label, speed_menu, checkable=True)
            act.setChecked(abs(float(self.cfg.get("anim_speed", 0.65)) - sp) < 0.02)
            act.triggered.connect(lambda checked, v=sp: self._set_anim_speed(v))
            speed_group.addAction(act)
            speed_menu.addAction(act)

        poll_menu = menu.addMenu("⏱ 轮询间隔")
        poll_group = QActionGroup(poll_menu)
        for secs, label in ((60, "1 分钟"), (180, "3 分钟"), (300, "5 分钟"), (600, "10 分钟")):
            act = QAction(label, poll_menu, checkable=True)
            act.setChecked(int(self.cfg.get("poll_interval_sec", 180)) == secs)
            act.triggered.connect(lambda checked, s=secs: self._set_poll(s))
            poll_group.addAction(act)
            poll_menu.addAction(act)

        demo_menu = menu.addMenu("🎭 演示模式（测试状态动画）")
        for preset, label in (
            ("full", "满血开心 (96%)"),
            ("normal", "正常待机 (68%)"),
            ("low", "低额度警告 (14%)"),
            ("empty", "额度耗尽 (0%)"),
            ("working", "Agent 工作中 (冲刺)"),
            ("review", "Agent 审查思考"),
            (None, "退出演示 · 恢复真实监控"),
        ):
            act = demo_menu.addAction(label)
            act.triggered.connect(lambda checked=False, p=preset: self._set_demo(p))

        menu.addSeparator()

        act_bar = QAction("显示底部迷你额度条", menu, checkable=True)
        act_bar.setChecked(bool(self.cfg.get("show_mini_bar", True)))
        act_bar.triggered.connect(lambda c: self._toggle_cfg("show_mini_bar", c))
        menu.addAction(act_bar)

        act_wander = QAction("允许桌面自由散步", menu, checkable=True)
        act_wander.setChecked(bool(self.cfg.get("wander_enabled", True)))
        act_wander.triggered.connect(lambda c: self._toggle_cfg("wander_enabled", c))
        menu.addAction(act_wander)

        act_top = QAction("窗口始终置顶", menu, checkable=True)
        act_top.setChecked(bool(self.cfg.get("always_on_top", True)))
        act_top.triggered.connect(lambda c: self._toggle_cfg("always_on_top", c))
        menu.addAction(act_top)

        act_bridge = menu.addAction("📋 复制 CLI /statusline 联动命令")
        act_bridge.triggered.connect(self._copy_bridge_command)

        menu.addSeparator()

        act_toggle = menu.addAction("👁 隐藏 / 显示桌宠")
        act_toggle.triggered.connect(self._toggle_visibility)

        act_quit = menu.addAction("❌ 退出")
        act_quit.triggered.connect(self._quit)
        return menu

    def _set_poll(self, secs: int) -> None:
        self.monitor.set_poll_interval(secs)
        save_config(self.cfg)
        self.tray.setContextMenu(self._build_menu())

    def _toggle_visibility(self) -> None:
        if self.isVisible():
            self.panel.hide()
            self.hide()
        else:
            self.show()
            self.raise_()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            if not self.isVisible():
                self.show()
            self.raise_()
            self._toggle_panel()

    def _quit(self) -> None:
        self._save_position()
        self.session_monitor.stop()
        self.panel.close()
        self.tray.hide()
        QApplication.quit()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.globalPosition().toPoint()
            self._window_origin = self.pos()
            self._dragging = False
            self._wander_dir = 0
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            self._build_menu().exec(QCursor.pos())
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_origin is not None and self._window_origin is not None:
            delta = event.globalPosition().toPoint() - self._drag_origin
            if delta.manhattanLength() > 4:
                self._dragging = True
                self.move(self._window_origin + delta)
                if self.panel.isVisible():
                    self._reposition_panel()
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if self._dragging:
                self._save_position()
            else:
                self._trigger_override("waving", 1.2)
                self._toggle_panel()
            self._drag_origin = None
            self._window_origin = None
            self._dragging = False
            event.accept()

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._trigger_override("jumping", 1.6)
            self.monitor.refresh_now()
            event.accept()


def main() -> None:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    pet = DesktopPetWindow()
    pet.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
