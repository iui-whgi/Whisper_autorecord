import sys
import os
import glob
import subprocess
from datetime import datetime

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget,
    QVBoxLayout, QHBoxLayout, QScrollArea,
    QPushButton, QLabel, QComboBox, QFrame, QSlider
)
from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QUrl
from PyQt6.QtGui import QFont, QMouseEvent

try:
    from AppKit import (
        NSEvent,
        NSEventMaskFlagsChanged,
        NSEventMaskKeyDown,
        NSEventModifierFlagOption,
    )
    from ApplicationServices import (
        AXIsProcessTrustedWithOptions,
        kAXTrustedCheckOptionPrompt,
    )
    _APPKIT = True
except ImportError:
    _APPKIT = False

try:
    from pynput import keyboard as _kb
except ImportError:
    _kb = None

WHISPER_CLI = "/Users/son/whisper.cpp/build/bin/whisper-cli"
MODEL       = "/Users/son/whisper.cpp/models/ggml-large-v3.bin"
TMP_PREFIX  = "/tmp/whisper_s"


def session_wav(n): return f"{TMP_PREFIX}{n}.wav"


class Worker(QThread):
    done = pyqtSignal(str)

    def __init__(self, lang, wav_path):
        super().__init__()
        self.lang = lang
        self.wav_path = wav_path

    def run(self):
        try:
            lang_arg = [] if self.lang == "auto" else ["-l", self.lang]
            txt_path = self.wav_path + ".txt"
            if os.path.exists(txt_path):
                os.remove(txt_path)
            proc = subprocess.run(
                [WHISPER_CLI, "-m", MODEL, "-f", self.wav_path, "-otxt"] + lang_arg,
                capture_output=True, text=True, timeout=300
            )
            result = ""
            if os.path.exists(txt_path):
                with open(txt_path) as f:
                    result = f.read().strip()
            if not result:
                result = f"[변환 실패] returncode:{proc.returncode}\n{proc.stderr[-300:]}"
        except Exception as e:
            result = f"[오류] {e}"
        self.done.emit(result)


class SessionCard(QFrame):
    def __init__(self, index, timestamp, text, wav_path, lang, parent=None):
        super().__init__(parent)
        self._wav_path = wav_path
        self._lang = lang
        self._regen_worker = None

        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet(
            "SessionCard{background:#f7f7f9;border:1px solid #e0e0e0;border-radius:10px;}"
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(6)

        # ── header ──
        header = QHBoxLayout()
        header.setSpacing(6)

        lbl = QLabel(f"#{index}  {timestamp}")
        lbl.setFont(QFont("Helvetica", 11))
        lbl.setStyleSheet("color:#999;border:none;background:transparent;")
        header.addWidget(lbl)
        header.addStretch()

        # play button
        self.play_btn = QPushButton("▶")
        self.play_btn.setFixedSize(20, 20)
        self.play_btn.setFont(QFont("Helvetica", 9))
        self.play_btn.setStyleSheet(
            "QPushButton{background:#6c5ce7;color:white;border:none;border-radius:4px;}"
            "QPushButton:hover{background:#5a4bd1;}"
        )
        self.play_btn.clicked.connect(self.toggle_play)
        header.addWidget(self.play_btn)

        # scrub slider
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.setFixedWidth(110)
        self.slider.setFixedHeight(16)
        self.slider.setStyleSheet(
            "QSlider::groove:horizontal{height:3px;background:#ddd;border-radius:2px;}"
            "QSlider::sub-page:horizontal{background:#6c5ce7;border-radius:2px;}"
            "QSlider::handle:horizontal{width:8px;height:8px;margin:-3px 0;"
            "background:#6c5ce7;border-radius:4px;}"
        )
        self.slider.mousePressEvent = self._slider_jump
        self.slider.sliderMoved.connect(self._on_drag)
        header.addWidget(self.slider)

        self.time_lbl = QLabel("0:00")
        self.time_lbl.setFont(QFont("Helvetica", 10))
        self.time_lbl.setFixedWidth(30)
        self.time_lbl.setStyleSheet("color:#bbb;border:none;background:transparent;")
        header.addWidget(self.time_lbl)

        # regenerate button
        self.regen_btn = QPushButton("↺")
        self.regen_btn.setFixedHeight(22)
        self.regen_btn.setFont(QFont("Helvetica", 12))
        self.regen_btn.setStyleSheet(
            "QPushButton{background:#27ae60;color:white;border:none;border-radius:4px;padding:0 8px;}"
            "QPushButton:hover{background:#1e8449;}"
            "QPushButton:disabled{background:#aaa;}"
        )
        self.regen_btn.clicked.connect(self.regenerate)
        header.addWidget(self.regen_btn)

        # copy button
        self.copy_btn = QPushButton("Copy")
        self.copy_btn.setFixedHeight(22)
        self.copy_btn.setFont(QFont("Helvetica", 10))
        self.copy_btn.setStyleSheet(
            "QPushButton{background:#3498db;color:white;border:none;border-radius:4px;padding:0 8px;}"
            "QPushButton:hover{background:#2980b9;}"
        )
        self.copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(self.body.text()))
        header.addWidget(self.copy_btn)
        layout.addLayout(header)

        # transcript text
        self.body = QLabel(text)
        self.body.setFont(QFont("Helvetica", 14))
        self.body.setStyleSheet("color:#111;border:none;background:transparent;")
        self.body.setWordWrap(True)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.body)

        # media player
        self._dur = 0
        self.player = QMediaPlayer()
        self.audio = QAudioOutput()
        self.player.setAudioOutput(self.audio)
        self.player.setSource(QUrl.fromLocalFile(wav_path))
        self.player.durationChanged.connect(self._on_duration)
        self.player.positionChanged.connect(self._on_position)
        self.player.playbackStateChanged.connect(self._on_state)

    # ── playback ──────────────────────────────────────

    def toggle_play(self):
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _slider_jump(self, e: QMouseEvent):
        if self._dur > 0:
            ms = int(e.position().x() / self.slider.width() * self._dur)
            self.player.setPosition(ms)
            self.slider.setValue(ms)

    def _on_drag(self, val):
        if self._dur > 0:
            self.player.setPosition(val)

    def _on_duration(self, ms):
        self._dur = ms
        self.slider.setRange(0, ms)

    def _on_position(self, ms):
        if not self.slider.isSliderDown():
            self.slider.setValue(ms)
        s = ms // 1000
        self.time_lbl.setText(f"{s//60}:{s%60:02d}")

    def _on_state(self, state):
        self.play_btn.setText("⏸" if state == QMediaPlayer.PlaybackState.PlayingState else "▶")

    # ── regenerate ────────────────────────────────────

    def regenerate(self):
        self.regen_btn.setEnabled(False)
        self.regen_btn.setText("…")
        self.body.setText("Transcribing…")
        self._regen_worker = Worker(self._lang, self._wav_path)
        self._regen_worker.done.connect(self._on_regen_done)
        self._regen_worker.start()

    def _on_regen_done(self, result):
        self.body.setText(result)
        QApplication.clipboard().setText(result)
        self.regen_btn.setEnabled(True)
        self.regen_btn.setText("↺")
        self._regen_worker = None


class MainWindow(QMainWindow):
    option_tapped = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Whisper Transcriber")
        self.resize(720, 580)
        self.recording = False
        self.ffmpeg_proc = None
        self.session_count = 0
        self.current_wav = None
        self._workers = []  # keep refs alive

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 14, 16, 16)
        root.setSpacing(10)

        # ── top bar ──
        bar = QHBoxLayout()
        bar.setSpacing(10)

        self.rec_btn = QPushButton("⏺  Record")
        self.rec_btn.setFixedHeight(42)
        self.rec_btn.setFont(QFont("Helvetica", 14, QFont.Weight.Bold))
        self.rec_btn.setStyleSheet(self._rec_style("#e74c3c"))
        self.rec_btn.clicked.connect(self.toggle)
        bar.addWidget(self.rec_btn)

        bar.addStretch()

        lang_label = QLabel("Lang:")
        lang_label.setFont(QFont("Helvetica", 13))
        bar.addWidget(lang_label)

        self.lang_box = QComboBox()
        self.lang_box.addItems(["en", "ko", "ja", "zh", "auto"])
        self.lang_box.setFont(QFont("Helvetica", 13))
        self.lang_box.setFixedHeight(36)
        bar.addWidget(self.lang_box)

        clear_btn = QPushButton("Clear All")
        clear_btn.setFixedHeight(36)
        clear_btn.setFont(QFont("Helvetica", 13))
        clear_btn.setStyleSheet(
            "QPushButton{background:#888;color:white;border:none;border-radius:6px;padding:0 14px;}"
            "QPushButton:hover{background:#555;}"
        )
        clear_btn.clicked.connect(self.clear_all)
        bar.addWidget(clear_btn)
        root.addLayout(bar)

        self.status = QLabel("Ready — press Record (or tap ⌥ Option)")
        self.status.setFont(QFont("Helvetica", 11))
        self.status.setStyleSheet("color:#888;")
        root.addWidget(self.status)

        # ── scroll area ──
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea{border:none;background:white;}")

        self.card_container = QWidget()
        self.card_container.setStyleSheet("background:white;")
        self.card_layout = QVBoxLayout(self.card_container)
        self.card_layout.setContentsMargins(0, 0, 0, 0)
        self.card_layout.setSpacing(10)
        self.card_layout.addStretch()

        self.scroll.setWidget(self.card_container)
        root.addWidget(self.scroll)

        # ── global hotkey: ⌥ Option 단독 탭으로 녹음 토글 ──
        # NSEvent 모니터 방식: CGEventTap과 달리 시스템 타임아웃으로
        # 비활성화되지 않으며, 손쉬운 사용 권한만 있으면 다른 앱에
        # 포커스가 있어도 동작한다. pynput은 AppKit이 없을 때의 폴백.
        self.option_tapped.connect(self.toggle)
        self._hotkey_listener = None
        self._ns_monitors = []
        self._opt_down = False
        self._opt_combo = False
        if _APPKIT:
            self._setup_ns_hotkey()
        elif _kb is not None:
            try:
                self._hotkey_listener = _kb.Listener(
                    on_press=self._on_global_press,
                    on_release=self._on_global_release,
                    daemon=True,
                )
                self._hotkey_listener.start()
            except Exception:
                self._hotkey_listener = None

    def _setup_ns_hotkey(self):
        trusted = AXIsProcessTrustedWithOptions(
            {kAXTrustedCheckOptionPrompt: True}
        )
        if not trusted:
            self.status.setText(
                "⚠️ 전역 단축키를 쓰려면: 시스템 설정 → 개인정보 보호 및 보안 → "
                "손쉬운 사용에서 Whisper(또는 python3.13)를 켠 뒤 앱을 재시작하세요"
            )

        def on_flags(event):
            opt = bool(event.modifierFlags() & NSEventModifierFlagOption)
            if opt and not self._opt_down:
                self._opt_down = True
                self._opt_combo = False
            elif not opt and self._opt_down:
                if not self._opt_combo:
                    self.option_tapped.emit()
                self._opt_down = False

        def on_keydown(event):
            if self._opt_down:
                # Option+다른 키 조합(특수문자 입력 등)은 토글로 취급하지 않음
                self._opt_combo = True

        def on_flags_local(event):
            on_flags(event)
            return event

        def on_keydown_local(event):
            on_keydown(event)
            return event

        self._ns_monitors = [
            NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                NSEventMaskFlagsChanged, on_flags),
            NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                NSEventMaskKeyDown, on_keydown),
            NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
                NSEventMaskFlagsChanged, on_flags_local),
            NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
                NSEventMaskKeyDown, on_keydown_local),
        ]

    # ── global hotkey (pynput 스레드에서 호출됨) ──────

    _OPT_KEYS = None

    def _is_option(self, key):
        if MainWindow._OPT_KEYS is None:
            MainWindow._OPT_KEYS = {
                k for k in (
                    getattr(_kb.Key, "alt", None),
                    getattr(_kb.Key, "alt_l", None),
                    getattr(_kb.Key, "alt_r", None),
                    getattr(_kb.Key, "alt_gr", None),
                ) if k is not None
            }
        return key in MainWindow._OPT_KEYS

    def _on_global_press(self, key):
        if self._is_option(key):
            self._opt_down = True
            self._opt_combo = False
        elif self._opt_down:
            # Option+다른 키 조합(특수문자 입력 등)은 토글로 취급하지 않음
            self._opt_combo = True

    def _on_global_release(self, key):
        if self._is_option(key):
            if self._opt_down and not self._opt_combo:
                self.option_tapped.emit()
            self._opt_down = False

    # ── actions ───────────────────────────────────────

    def toggle(self):
        if not self.recording:
            self.start_recording()
        else:
            self.stop_and_transcribe()

    def start_recording(self):
        self.recording = True
        self.session_count += 1
        self.current_wav = session_wav(self.session_count)
        self.rec_btn.setText("⏹  Stop")
        self.rec_btn.setStyleSheet(self._rec_style("#e67e22"))
        self.status.setText("● Recording…  (Stop 또는 ⌥ Option 키로 종료)")
        self.ffmpeg_proc = subprocess.Popen(
            ["/opt/homebrew/bin/ffmpeg", "-y", "-f", "avfoundation", "-i", ":3",
             "-ar", "16000", "-ac", "1", self.current_wav],
            stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL
        )

    def stop_and_transcribe(self):
        self.recording = False
        if self.ffmpeg_proc:
            self.ffmpeg_proc.terminate()
            self.ffmpeg_proc.wait()

        # 바로 Record 상태로 복귀 — transcribing 중에도 녹음 가능
        self.rec_btn.setText("⏺  Record")
        self.rec_btn.setStyleSheet(self._rec_style("#e74c3c"))
        self.status.setText(f"⏳ #{self.session_count} transcribing…  (바로 녹음 가능)")

        wav = self.current_wav
        n = self.session_count
        lang = self.lang_box.currentText()

        worker = Worker(lang, wav)
        worker.done.connect(lambda result: self.show_result(result, wav, n, lang))
        worker.finished.connect(lambda: self._workers.remove(worker) if worker in self._workers else None)
        self._workers.append(worker)
        worker.start()

    def show_result(self, result, wav_path, session_n, lang):
        # 클립보드 먼저
        QApplication.clipboard().setText(result)

        timestamp = datetime.now().strftime("%H:%M:%S")
        card = SessionCard(session_n, timestamp, result, wav_path, lang)
        self.card_layout.insertWidget(0, card)
        self.status.setText(f"✓ #{session_n} 클립보드 복사 완료")

    def clear_all(self):
        while self.card_layout.count() > 1:
            item = self.card_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._cleanup_files()
        self.session_count = 0
        self.status.setText("Cleared")

    def closeEvent(self, event):
        self._cleanup_files()
        event.accept()

    def _cleanup_files(self):
        for f in glob.glob(f"{TMP_PREFIX}*.wav") + glob.glob(f"{TMP_PREFIX}*.txt"):
            try:
                os.remove(f)
            except Exception:
                pass

    def _rec_style(self, color):
        return (
            f"QPushButton{{background:{color};color:white;border:none;"
            f"border-radius:8px;padding:0 20px;}}"
            f"QPushButton:hover{{background:{color}cc;}}"
            f"QPushButton:disabled{{background:#aaa;}}"
        )


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    win = MainWindow()
    win.show()
    sys.exit(app.exec())
