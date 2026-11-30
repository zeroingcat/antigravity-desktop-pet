from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from quota_monitor import QuotaBucket, QuotaSnapshot
from session_monitor import SessionSnapshot, format_relative_time, format_tokens


def quota_color(fraction: Optional[float]) -> str:
    if fraction is None:
        return "#94A3B8"
    if fraction >= 0.50:
        return "#34D399"
    if fraction >= 0.20:
        return "#FBBF24"
    return "#F87171"


TONE_COLORS = {
    "busy": ("#5FE3C0", "rgba(95, 227, 192, 0.14)", "rgba(95, 227, 192, 0.35)"),
    "thinking": ("#93A2FF", "rgba(147, 162, 255, 0.14)", "rgba(147, 162, 255, 0.35)"),
    "done": ("#FFCB6B", "rgba(255, 203, 107, 0.14)", "rgba(255, 203, 107, 0.35)"),
    "error": ("#FF7A85", "rgba(255, 122, 133, 0.14)", "rgba(255, 122, 133, 0.35)"),
    "idle": ("#94A3B8", "rgba(148, 163, 184, 0.14)", "rgba(148, 163, 184, 0.28)"),
    "muted": ("#7E8AA0", "rgba(126, 138, 160, 0.14)", "rgba(126, 138, 160, 0.25)"),
}


def _elide_text(text: str, max_chars: int = 34) -> str:
    s = (text or "").strip()
    if len(s) <= max_chars:
        return s
    return s[: max_chars - 1] + "…"


class QuotaDetailPanel(QWidget):
    """Translucent dark floating card displaying active conversation, progress, and Antigravity quotas."""

    refresh_requested = Signal()
    demo_requested = Signal()
    copy_bridge_requested = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._tone = "muted"
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(324)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 13)
        root.setSpacing(9)

        header = QHBoxLayout()
        header.setSpacing(7)
        self.status_dot = QLabel("●")
        self.status_dot.setStyleSheet("color: #7E8AA0; font-size: 9px;")
        self.title_lbl = QLabel("Antigravity · 状态监控")
        self.title_lbl.setStyleSheet(
            "color: #CBD5E1; font-size: 11px; font-weight: 700; "
            "letter-spacing: 0.5px; font-family: 'Microsoft YaHei UI';"
        )
        self.session_pill = QLabel("空闲")
        self.session_pill.setStyleSheet(
            "color: #94A3B8; background: rgba(148, 163, 184, 0.14); "
            "border: 1px solid rgba(148, 163, 184, 0.25); border-radius: 9px; "
            "padding: 2px 8px; font-size: 10px; font-weight: 600; font-family: 'Microsoft YaHei UI';"
        )
        close_btn = QPushButton("×")
        close_btn.setFixedSize(20, 20)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            "QPushButton { color: #7E8AA0; background: transparent; border: none; font-size: 14px; }"
            "QPushButton:hover { color: #F8FAFC; background: rgba(255,255,255,0.1); border-radius: 10px; }"
        )
        close_btn.clicked.connect(self.hide)

        header.addWidget(self.status_dot)
        header.addWidget(self.title_lbl)
        header.addStretch(1)
        header.addWidget(self.session_pill)
        header.addWidget(close_btn)
        root.addLayout(header)

        session_box = QVBoxLayout()
        session_box.setSpacing(4)

        self.conv_title_lbl = QLabel("正在读取当前对话…")
        self.conv_title_lbl.setStyleSheet(
            "color: #F8FAFC; font-size: 13px; font-weight: 700; font-family: 'Microsoft YaHei UI';"
        )
        session_box.addWidget(self.conv_title_lbl)

        self.conv_sub_lbl = QLabel("—")
        self.conv_sub_lbl.setStyleSheet(
            "color: #8A96AC; font-size: 10px; font-family: 'Microsoft YaHei UI';"
        )
        session_box.addWidget(self.conv_sub_lbl)

        self.conv_focus_lbl = QLabel("")
        self.conv_focus_lbl.setWordWrap(True)
        self.conv_focus_lbl.setVisible(False)
        self.conv_focus_lbl.setStyleSheet(
            "color: #A5B4FC; font-size: 11px; padding-top: 2px; font-family: 'Microsoft YaHei UI';"
        )
        session_box.addWidget(self.conv_focus_lbl)

        self.task_widget = QWidget()
        task_v = QVBoxLayout(self.task_widget)
        task_v.setContentsMargins(0, 4, 0, 0)
        task_v.setSpacing(4)
        task_top = QHBoxLayout()
        task_top.setSpacing(6)
        task_tag = QLabel("任务进度")
        task_tag.setStyleSheet("color: #8A96AC; font-size: 10px; font-family: 'Microsoft YaHei UI';")
        self.task_num_lbl = QLabel("0/0")
        self.task_num_lbl.setStyleSheet(
            "color: #E2E8F0; font-size: 10px; font-weight: 700; font-family: 'Consolas';"
        )
        self.task_pct_lbl = QLabel("")
        self.task_pct_lbl.setStyleSheet(
            "color: #8A96AC; font-size: 10px; font-family: 'Microsoft YaHei UI';"
        )
        task_top.addWidget(task_tag)
        task_top.addWidget(self.task_num_lbl)
        task_top.addStretch(1)
        task_top.addWidget(self.task_pct_lbl)
        task_v.addLayout(task_top)

        self.task_bar = QProgressBar()
        self.task_bar.setRange(0, 100)
        self.task_bar.setValue(0)
        self.task_bar.setTextVisible(False)
        self.task_bar.setFixedHeight(5)
        self.task_bar.setStyleSheet(
            "QProgressBar { background: rgba(255, 255, 255, 0.08); border-radius: 2px; border: none; }"
            "QProgressBar::chunk { background: #5FE3C0; border-radius: 2px; }"
        )
        task_v.addWidget(self.task_bar)
        self.task_widget.setVisible(False)
        session_box.addWidget(self.task_widget)

        root.addLayout(session_box)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("background: rgba(148, 163, 184, 0.16); max-height: 1px; border: none;")
        root.addWidget(sep)

        q_header = QHBoxLayout()
        q_header.setSpacing(8)
        q_title = QLabel("模型额度")
        q_title.setStyleSheet(
            "color: #CBD5E1; font-size: 11px; font-weight: 700; font-family: 'Microsoft YaHei UI';"
        )
        self.badge_lbl = QLabel("初始化")
        self.badge_lbl.setStyleSheet(
            "color: #CBD5E1; background: rgba(148, 163, 184, 0.18); "
            "border-radius: 7px; padding: 1px 7px; font-size: 10px; font-family: 'Microsoft YaHei UI';"
        )
        q_header.addWidget(q_title)
        q_header.addStretch(1)
        q_header.addWidget(self.badge_lbl)
        root.addLayout(q_header)

        self.body_layout = QVBoxLayout()
        self.body_layout.setSpacing(7)
        root.addLayout(self.body_layout)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.updated_lbl = QLabel("尚未更新")
        self.updated_lbl.setStyleSheet(
            "color: #7E8AA0; font-size: 10px; font-family: 'Microsoft YaHei UI';"
        )
        self.refresh_btn = QPushButton("刷新额度")
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.setStyleSheet(
            "QPushButton { color: #E2E8F0; background: rgba(56, 189, 248, 0.20); "
            "border: 1px solid rgba(56, 189, 248, 0.42); border-radius: 7px; "
            "padding: 3px 10px; font-size: 10px; font-family: 'Microsoft YaHei UI'; }"
            "QPushButton:hover { background: rgba(56, 189, 248, 0.34); }"
        )
        self.refresh_btn.clicked.connect(self.refresh_requested.emit)

        footer.addWidget(self.updated_lbl)
        footer.addStretch(1)
        footer.addWidget(self.refresh_btn)
        root.addLayout(footer)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        rect = self.rect().adjusted(1, 1, -1, -1)
        path.addRoundedRect(rect, 15, 15)
        painter.fillPath(path, QColor(15, 18, 27, 242))
        painter.setPen(QColor(148, 163, 184, 64))
        painter.drawPath(path)

        fg_hex = TONE_COLORS.get(self._tone, TONE_COLORS["muted"])[0]
        accent = QColor(fg_hex)
        grad = QLinearGradient(18, 1, self.width() - 18, 1)
        transparent = QColor(accent)
        transparent.setAlpha(0)
        grad.setColorAt(0.0, transparent)
        grad.setColorAt(0.5, accent)
        grad.setColorAt(1.0, transparent)
        painter.fillRect(18, 1, max(0, self.width() - 36), 2, grad)

    def _clear_body(self) -> None:
        while self.body_layout.count():
            item = self.body_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            elif item.layout() is not None:
                sub = item.layout()
                while sub.count():
                    s_item = sub.takeAt(0)
                    if s_item.widget():
                        s_item.widget().deleteLater()

    def update_session(self, sess: SessionSnapshot) -> None:
        self._tone = sess.status_tone if sess.ok else "muted"
        fg, bg, bd = TONE_COLORS.get(self._tone, TONE_COLORS["muted"])
        self.status_dot.setStyleSheet(f"color: {fg}; font-size: 9px;")
        self.session_pill.setText(sess.status_label if sess.ok else "未检测到对话")
        self.session_pill.setStyleSheet(
            f"color: {fg}; background: {bg}; border: 1px solid {bd}; "
            "border-radius: 9px; padding: 2px 8px; font-size: 10px; "
            "font-weight: 600; font-family: 'Microsoft YaHei UI';"
        )

        if sess.ok:
            self.conv_title_lbl.setText(_elide_text(sess.title, 28))
            self.conv_title_lbl.setToolTip(
                f"{sess.title}\n会话 ID: {sess.conversation_id[:8]}"
            )
            bits: list[str] = []
            if sess.model_display:
                bits.append(sess.model_display)
            if sess.tool_calls > 0:
                bits.append(f"{sess.tool_calls} 次调用")
            tok = format_tokens(sess.context_tokens)
            if tok:
                bits.append(f"{tok} 上下文")
            bits.append(format_relative_time(sess.last_event_at))
            self.conv_sub_lbl.setText(" · ".join(bits))

            detail_line = ""
            if sess.current_step_title and sess.status_code in ("running", "thinking"):
                detail_line = f"▸ 正在：{sess.current_step_title}"
            elif sess.focus and sess.status_code in ("running", "thinking"):
                detail_line = f"▸ {sess.focus}"
            elif sess.last_tool_summary and sess.status_code == "running":
                detail_line = f"▸ {sess.last_tool_summary}"

            if detail_line:
                self.conv_focus_lbl.setText(_elide_text(detail_line, 44))
                self.conv_focus_lbl.setVisible(True)
            else:
                self.conv_focus_lbl.setVisible(False)

            if sess.steps_total > 0:
                pct = round((sess.steps_done / sess.steps_total) * 100)
                self.task_num_lbl.setText(f"{sess.steps_done}/{sess.steps_total}")
                if sess.steps_doing > 0:
                    self.task_pct_lbl.setText(f"{pct}% · 进行中 {sess.steps_doing}")
                elif sess.steps_done >= sess.steps_total:
                    self.task_pct_lbl.setText("100% · 全部完成")
                else:
                    self.task_pct_lbl.setText(f"{pct}%")
                self.task_bar.setValue(pct)
                bar_color = "#FFCB6B" if sess.steps_done >= sess.steps_total else "#5FE3C0"
                self.task_bar.setStyleSheet(
                    "QProgressBar { background: rgba(255, 255, 255, 0.08); border-radius: 2px; border: none; }"
                    f"QProgressBar::chunk {{ background: {bar_color}; border-radius: 2px; }}"
                )
                self.task_widget.setVisible(True)
            else:
                self.task_widget.setVisible(False)
        else:
            self.conv_title_lbl.setText("未检测到 Antigravity 对话")
            self.conv_title_lbl.setToolTip("")
            self.conv_sub_lbl.setText("打开 Antigravity 发起对话后会自动同步进度")
            self.conv_focus_lbl.setVisible(False)
            self.task_widget.setVisible(False)

        self.update()
        self.adjustSize()

    def update_snapshot(
        self,
        snap: QuotaSnapshot,
        selected_bucket: Optional[QuotaBucket] = None,
    ) -> None:
        self._clear_body()

        badge_map = {
            "statusline": ("CLI 实时联动", "#34D399", "rgba(52, 211, 153, 0.18)"),
            "cli": ("CLI 轮询中", "#38BDF8", "rgba(56, 189, 248, 0.18)"),
            "demo": ("演示模式", "#C084FC", "rgba(192, 132, 252, 0.20)"),
            "unavailable": ("未连接 agy", "#FBBF24", "rgba(251, 191, 36, 0.18)"),
        }
        text, fg, bg = badge_map.get(snap.source, ("未知", "#CBD5E1", "rgba(148,163,184,0.18)"))
        self.badge_lbl.setText(text)
        self.badge_lbl.setStyleSheet(
            f"color: {fg}; background: {bg}; border-radius: 7px; "
            "padding: 1px 7px; font-size: 10px; font-weight: 600; font-family: 'Microsoft YaHei UI';"
        )

        if snap.buckets:
            for b in snap.buckets:
                pct = max(0, min(100, round(b.remaining_fraction * 100)))
                color = quota_color(b.remaining_fraction)
                is_selected = selected_bucket is not None and (
                    (b.bucket_id and b.bucket_id == selected_bucket.bucket_id)
                    or b.name == selected_bucket.name
                )

                row_widget = QWidget()
                if is_selected:
                    row_widget.setStyleSheet(
                        "background: rgba(56, 189, 248, 0.08); "
                        "border: 1px solid rgba(56, 189, 248, 0.26); "
                        "border-radius: 8px;"
                    )
                v = QVBoxLayout(row_widget)
                v.setContentsMargins(7, 5, 7, 5) if is_selected else v.setContentsMargins(2, 1, 2, 1)
                v.setSpacing(3)

                top = QHBoxLayout()
                top.setSpacing(6)
                name_lbl = QLabel(b.name)
                name_lbl.setStyleSheet(
                    f"color: {'#F8FAFC' if is_selected else '#CBD5E1'}; "
                    "background: transparent; border: none; "
                    f"font-size: 11px; font-weight: {'700' if is_selected else '600'}; "
                    "font-family: 'Microsoft YaHei UI';"
                )
                top.addWidget(name_lbl)

                if is_selected:
                    active_tag = QLabel("使用中")
                    active_tag.setStyleSheet(
                        "color: #38BDF8; background: rgba(56, 189, 248, 0.18); "
                        "border: none; border-radius: 5px; padding: 1px 5px; "
                        "font-size: 9px; font-weight: 700; font-family: 'Microsoft YaHei UI';"
                    )
                    top.addWidget(active_tag)

                top.addStretch(1)
                pct_lbl = QLabel(f"{pct}%")
                pct_lbl.setStyleSheet(
                    f"color: {color}; background: transparent; border: none; "
                    "font-size: 11px; font-weight: 700; font-family: 'Consolas';"
                )
                top.addWidget(pct_lbl)
                v.addLayout(top)

                bar = QProgressBar()
                bar.setRange(0, 100)
                bar.setValue(pct)
                bar.setTextVisible(False)
                bar.setFixedHeight(6)
                bar.setStyleSheet(
                    "QProgressBar { background: rgba(148, 163, 184, 0.16); border-radius: 3px; border: none; }"
                    f"QProgressBar::chunk {{ background: {color}; border-radius: 3px; }}"
                )
                v.addWidget(bar)

                if b.reset_text:
                    rst_lbl = QLabel(b.reset_text)
                    rst_lbl.setStyleSheet(
                        "color: #7E8AA0; background: transparent; border: none; "
                        "font-size: 9px; font-family: 'Microsoft YaHei UI';"
                    )
                    v.addWidget(rst_lbl)

                self.body_layout.addWidget(row_widget)
        else:
            msg = QLabel(snap.error_message or "暂无配额数据")
            msg.setWordWrap(True)
            msg.setStyleSheet(
                "color: #CBD5E1; font-size: 11px; line-height: 1.5; font-family: 'Microsoft YaHei UI';"
            )
            self.body_layout.addWidget(msg)

            btn_row = QHBoxLayout()
            btn_row.setSpacing(8)
            demo_btn = QPushButton("开启演示模式")
            demo_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            demo_btn.setStyleSheet(
                "QPushButton { color: #F5D0FE; background: rgba(192, 132, 252, 0.22); "
                "border: 1px solid rgba(192, 132, 252, 0.45); border-radius: 7px; "
                "padding: 5px 10px; font-size: 11px; font-family: 'Microsoft YaHei UI'; }"
                "QPushButton:hover { background: rgba(192, 132, 252, 0.35); }"
            )
            demo_btn.clicked.connect(self.demo_requested.emit)

            copy_btn = QPushButton("复制联动命令")
            copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            copy_btn.setStyleSheet(
                "QPushButton { color: #CBD5E1; background: rgba(148, 163, 184, 0.18); "
                "border: 1px solid rgba(148, 163, 184, 0.35); border-radius: 7px; "
                "padding: 5px 10px; font-size: 11px; font-family: 'Microsoft YaHei UI'; }"
                "QPushButton:hover { background: rgba(148, 163, 184, 0.30); }"
            )
            copy_btn.clicked.connect(self.copy_bridge_requested.emit)

            btn_row.addWidget(demo_btn)
            btn_row.addWidget(copy_btn)
            self.body_layout.addLayout(btn_row)

        ts = time.strftime("%H:%M:%S", time.localtime(snap.updated_at))
        self.updated_lbl.setText(f"额度更新于 {ts}")
        self.adjustSize()
