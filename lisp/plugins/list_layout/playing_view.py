# This file is part of Linux Show Player
#
# Copyright 2016 Francesco Ceruti <ceppofrancy@gmail.com>
#
# Linux Show Player is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# Linux Show Player is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with Linux Show Player.  If not, see <http://www.gnu.org/licenses/>.

import re

from PyQt5.QtCore import QEvent, QVariantAnimation, Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from lisp.backend.audio_utils import fader_to_slider, slider_to_fader
from lisp.core.signal import Connection
from lisp.cues.cue import CueState
from lisp.cues.cue_time import CueTime
from lisp.cues.media_cue import MediaCue
from lisp.ui.cue_play import execute_cue_with_modifiers
from lisp.ui.icons import IconTheme
from lisp.ui.ui_utils import translate
from lisp.ui.widgets import QClickSlider
from lisp.ui.widgets.elidedlabel import ElidedLabel

# Maximum number of entries (playing + recently played) kept in the list.
# Playing cues are never dropped, only the oldest played ones.
MAX_ENTRIES = 20


def display_name(name):
    """Cue names may contain <br> (used by the cart buttons)."""
    name = re.sub(r"<br\s*/?>", " · ", name or "", flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", name).strip()


class CueRowWidget(QWidget):
    """One line per cue: state, icon, name, seek bar and volume.

    Left press acts like pressing the cue in the layout (start/stop), middle
    press asks to remove the row, the mouse wheel changes the volume of a
    playing cue. The row looks the same whether the cue is playing or not,
    only its state light and background change.
    """

    HEIGHT = 34
    ICON_SIZE = 16
    VOLUME_RANGE = 1000
    # Volume slider steps for one wheel notch, and the time to glide there
    WHEEL_STEP = 25
    WHEEL_GLIDE_MS = 120

    PLAYING_ALPHA = 70
    FADEIN_RGBA = (0, 162, 34, 140)
    FADEOUT_RGBA = (200, 40, 40, 140)

    pressed = pyqtSignal(object)
    removeRequested = pyqtSignal(object)

    def __init__(self, cue, **kwargs):
        super().__init__(**kwargs)
        self.setFocusPolicy(Qt.NoFocus)
        self.setLayout(QHBoxLayout(self))
        self.layout().setContentsMargins(0, 0, 0, 1)

        self.cue = cue
        self._volume_element = None
        # Flip the wheel direction (e.g. touchpad with natural scrolling)
        self.invertWheel = False

        # Use this to avoid transparent background
        self.rowWidget = QWidget(self)
        self.rowWidget.setObjectName("CueRow")
        self.rowLayout = QHBoxLayout(self.rowWidget)
        self.rowLayout.setContentsMargins(6, 2, 6, 2)
        self.rowLayout.setSpacing(6)
        self.layout().addWidget(self.rowWidget)

        self.stateIcon = QLabel(self.rowWidget)
        self.stateIcon.setFixedSize(self.ICON_SIZE, self.ICON_SIZE)
        self.rowLayout.addWidget(self.stateIcon)

        self.cueIcon = QLabel(self.rowWidget)
        self.cueIcon.setFixedSize(self.ICON_SIZE, self.ICON_SIZE)
        self.rowLayout.addWidget(self.cueIcon)

        self.nameLabel = ElidedLabel(self.rowWidget)
        self.nameLabel.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.rowLayout.addWidget(self.nameLabel, 4)

        self.seekSlider = QClickSlider(Qt.Horizontal, self.rowWidget)
        self.seekSlider.setFocusPolicy(Qt.NoFocus)
        self.seekSlider.setSizePolicy(
            QSizePolicy.Ignored, QSizePolicy.Preferred
        )
        self.seekSlider.setToolTip(translate("ListLayout", "Position"))
        self.rowLayout.addWidget(self.seekSlider, 3)

        self.volumeIcon = QLabel(self.rowWidget)
        self.volumeIcon.setPixmap(
            IconTheme.get("audio-volume-high").pixmap(
                self.ICON_SIZE, self.ICON_SIZE
            )
        )
        self.rowLayout.addWidget(self.volumeIcon)

        self.volumeSlider = QClickSlider(Qt.Horizontal, self.rowWidget)
        self.volumeSlider.setObjectName("VolumeSlider")
        self.volumeSlider.setFocusPolicy(Qt.NoFocus)
        self.volumeSlider.setRange(0, self.VOLUME_RANGE)
        self.volumeSlider.setPageStep(10)
        self.volumeSlider.setSizePolicy(
            QSizePolicy.Ignored, QSizePolicy.Preferred
        )
        self.volumeSlider.setToolTip(translate("ListLayout", "Volume"))
        self.volumeSlider.valueChanged.connect(
            self._change_volume, Qt.DirectConnection
        )
        self.rowLayout.addWidget(self.volumeSlider, 4)

        # The wheel changes the volume, also over the sliders
        self.seekSlider.installEventFilter(self)
        self.volumeSlider.installEventFilter(self)
        self._volume_glide = QVariantAnimation(self)
        self._volume_glide.setDuration(self.WHEEL_GLIDE_MS)
        self._volume_glide.valueChanged.connect(
            lambda value: self.volumeSlider.setValue(round(value))
        )

        self._name_changed(cue.name)
        cue.changed("name").connect(self._name_changed, Connection.QtQueued)
        self._icon_changed(cue.icon)
        cue.changed("icon").connect(self._icon_changed, Connection.QtQueued)

        cue.started.connect(self._update_state, Connection.QtQueued)
        cue.paused.connect(self._update_state, Connection.QtQueued)
        cue.stopped.connect(self._update_state, Connection.QtQueued)
        cue.interrupted.connect(self._update_state, Connection.QtQueued)
        cue.end.connect(self._update_state, Connection.QtQueued)
        cue.error.connect(self._update_state, Connection.QtQueued)
        cue.fadein_start.connect(self._update_state, Connection.QtQueued)
        cue.fadein_end.connect(self._update_state, Connection.QtQueued)
        cue.fadeout_start.connect(self._update_state, Connection.QtQueued)
        cue.fadeout_end.connect(self._update_state, Connection.QtQueued)

        self._cue_time = CueTime(cue)
        self._cue_time.notify.connect(self._update_time, Connection.QtQueued)

        if isinstance(cue, MediaCue):
            self.seekSlider.sliderMoved.connect(cue.media.seek)
            self.seekSlider.sliderJumped.connect(cue.media.seek)

            self._volume_element = cue.media.element("Volume")
            if self._volume_element is not None:
                self._volume_element.changed("volume").connect(
                    self._reset_volume, Connection.QtQueued
                )

        if self._volume_element is None:
            self.volumeIcon.hide()
            self.volumeSlider.hide()

        self._reset_volume()
        self._update_state()

    def updateSize(self, width):
        self.resize(width, self.HEIGHT)

    def _name_changed(self, name):
        name = display_name(name)
        self.nameLabel.setText(name)
        self.setToolTip(
            "{}\n{}".format(
                name,
                translate(
                    "ListLayout",
                    "Click to start/stop (Ctrl: louder, Shift: quieter), "
                    "wheel for volume, middle-click to remove",
                ),
            )
        )

    def _icon_changed(self, icon):
        self.cueIcon.setPixmap(
            IconTheme.get(icon).pixmap(self.ICON_SIZE, self.ICON_SIZE)
        )

    def _update_state(self, *_):
        state = self.cue.state
        running = bool(state & CueState.Running)
        paused = bool(state & CueState.Pause)

        if running:
            icon = "led-running"
        elif paused:
            icon = "led-pause"
        elif state & CueState.Error:
            icon = "led-error"
        else:
            icon = "led-off"
        self.stateIcon.setPixmap(
            IconTheme.get(icon).pixmap(self.ICON_SIZE, self.ICON_SIZE)
        )

        if running and self.cue.is_fading_out():
            rgba = self.FADEOUT_RGBA
        elif running and self.cue.is_fading_in():
            rgba = self.FADEIN_RGBA
        elif running or paused:
            color = QApplication.palette().highlight().color()
            rgba = (
                color.red(),
                color.green(),
                color.blue(),
                self.PLAYING_ALPHA,
            )
        else:
            rgba = None

        if rgba is not None:
            self.rowWidget.setStyleSheet(
                "#CueRow {{ background-color: rgba({}, {}, {}, {}); }}".format(
                    *rgba
                )
            )
        else:
            self.rowWidget.setStyleSheet("")

        self.seekSlider.setMaximum(max(self.cue.duration, 1))
        self.seekSlider.setEnabled(
            (running or paused) and isinstance(self.cue, MediaCue)
        )
        self.volumeSlider.setEnabled(running)

        if not (running or paused):
            self._volume_glide.stop()
            self.seekSlider.setValue(0)
            self._reset_volume()

    def _update_time(self, time):
        if not self.seekSlider.isSliderDown():
            self.seekSlider.setValue(max(time, 0))

    def _reset_volume(self, *_):
        if self._volume_element is not None:
            self.volumeSlider.blockSignals(True)
            self.volumeSlider.setValue(
                round(
                    fader_to_slider(self._volume_element.volume)
                    * self.VOLUME_RANGE
                )
            )
            self.volumeSlider.blockSignals(False)

    def _change_volume(self, value):
        if self._volume_element is not None:
            self._volume_element.live_volume = slider_to_fader(
                value / self.VOLUME_RANGE
            )

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Wheel:
            if self._wheel_volume(event):
                return True
            # Not playing: let the list scroll
            event.ignore()
            return True

        return super().eventFilter(watched, event)

    def wheelEvent(self, event):
        if not self._wheel_volume(event):
            event.ignore()

    def _wheel_volume(self, event):
        if (
            not self.volumeSlider.isEnabled()
            or not self.volumeSlider.isVisible()
        ):
            return False

        notches = event.angleDelta().y() / 120
        if event.inverted():
            notches = -notches
        if self.invertWheel:
            notches = -notches
        if notches == 0:
            return False

        if self._volume_glide.state() == QVariantAnimation.Running:
            start = self._volume_glide.endValue()
        else:
            start = self.volumeSlider.value()

        target = max(
            0, min(self.VOLUME_RANGE, start + notches * self.WHEEL_STEP)
        )

        self._volume_glide.stop()
        self._volume_glide.setStartValue(float(self.volumeSlider.value()))
        self._volume_glide.setEndValue(float(target))
        self._volume_glide.start()

        event.accept()
        return True

    def mousePressEvent(self, event):
        if event.button() == Qt.MiddleButton:
            event.accept()
            self.removeRequested.emit(self.cue)
            return

        # Presses on the sliders are handled (or ignored) by them
        if isinstance(self.childAt(event.pos()), QSlider):
            event.accept()
            return

        if event.button() == Qt.LeftButton:
            event.accept()
            self.pressed.emit(self.cue)
        else:
            super().mousePressEvent(event)


class RunningCuesListWidget(QListWidget):
    """Playing cues and recently played cues, most recently started on top."""

    focusRequested = pyqtSignal(object)

    def __init__(self, running_model, cue_model, config, **kwargs):
        super().__init__(**kwargs)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(self.ScrollPerPixel)
        self.setFocusPolicy(Qt.NoFocus)
        self.setSelectionMode(self.NoSelection)
        self.verticalScrollBar().rangeChanged.connect(self._relayout)

        self._config = config
        self._invert_wheel = bool(config.get("playingPanel.invertWheel", False))

        # cue -> QListWidgetItem
        self._entries = {}
        self._playing = set()

        self._running_model = running_model
        self._running_model.item_added.connect(
            self._cue_started, Connection.QtQueued
        )
        self._running_model.item_removed.connect(
            self._cue_stopped, Connection.QtQueued
        )
        self._running_model.model_reset.connect(
            self._model_reset, Connection.QtQueued
        )

        # Forget cues removed from the show
        self._cue_model = cue_model
        self._cue_model.item_removed.connect(
            self._remove_entry, Connection.QtQueued
        )
        self._cue_model.model_reset.connect(
            self._model_reset, Connection.QtQueued
        )

        # Kept for the layouts menu options, rows always show seek and volume
        self.dbmeter_visible = False
        self.seek_visible = False
        self.accurate_time = False

    def _cue_started(self, cue):
        # New cues go on top, a cue already in the list keeps its place
        if cue not in self._entries:
            self._insert_entry(cue, 0)

        self._playing.add(cue)
        self._trim()

    def _cue_stopped(self, cue):
        # The row stays in place and updates itself
        self._playing.discard(cue)

    def _model_reset(self):
        for cue in list(self._entries.keys()):
            self._remove_entry(cue)

    def _insert_entry(self, cue, row):
        widget = CueRowWidget(cue, parent=self)
        widget.pressed.connect(execute_cue_with_modifiers)
        widget.removeRequested.connect(self._remove_entry)
        widget.invertWheel = self._invert_wheel
        widget.updateSize(self.viewport().width())

        item = QListWidgetItem()
        item.setSizeHint(widget.size())

        self.insertItem(row, item)
        self.setItemWidget(item, widget)
        self._entries[cue] = item

    def _remove_entry(self, cue):
        item = self._entries.pop(cue, None)
        if item is None:
            return

        self._playing.discard(cue)

        widget = self.itemWidget(item)
        self.removeItemWidget(item)
        self.takeItem(self.row(item))

        if widget is not None:
            widget.hide()
            widget.deleteLater()

    def _trim(self):
        """Drop the oldest played entries above MAX_ENTRIES."""
        row = self.count() - 1
        while self.count() > MAX_ENTRIES and row >= 0:
            cue = self._cue_at(row)
            if cue is not None and cue not in self._playing:
                self._remove_entry(cue)
            row -= 1

    def _cue_at(self, row):
        widget = self.itemWidget(self.item(row))
        return getattr(widget, "cue", None)

    def clear_played(self):
        """Remove every cue that is not playing."""
        for cue in list(self._entries.keys()):
            if cue not in self._playing:
                self._remove_entry(cue)

    def set_invert_wheel(self, invert):
        self._invert_wheel = bool(invert)
        for n in range(self.count()):
            widget = self.itemWidget(self.item(n))
            if widget is not None:
                widget.invertWheel = self._invert_wheel

        self._config.update({"playingPanel": {"invertWheel": invert}})
        self._config.write()

    def contextMenuEvent(self, event):
        item = self.itemAt(self.viewport().mapFromGlobal(event.globalPos()))
        if item is None:
            return

        cue = getattr(self.itemWidget(item), "cue", None)
        if cue is None:
            return

        menu = QMenu(self)
        menu.addAction(
            translate("ListLayout", "Focus in cue list"),
            lambda: self.focusRequested.emit(cue),
        )
        menu.addAction(
            translate("ListLayout", "Remove from list"),
            lambda: self._remove_entry(cue),
        )
        menu.addSeparator()
        invert = menu.addAction(
            translate("ListLayout", "Invert wheel direction")
        )
        invert.setCheckable(True)
        invert.setChecked(self._invert_wheel)
        invert.toggled.connect(self.set_invert_wheel)

        menu.exec(event.globalPos())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self, *_):
        width = self.viewport().width()
        for n in range(self.count()):
            item = self.item(n)
            widget = self.itemWidget(item)
            if widget is None:
                # Row being inserted, its widget is not set yet
                continue

            widget.updateSize(width)
            if item.sizeHint() != widget.size():
                item.setSizeHint(widget.size())


class PlayingPanel(QWidget):
    """The playing / recently played list with a "Stop all" button on top."""

    stopAllRequested = pyqtSignal()

    def __init__(self, running_model, cue_model, config, **kwargs):
        super().__init__(**kwargs)
        self.setLayout(QVBoxLayout())
        self.layout().setContentsMargins(0, 0, 0, 0)
        self.layout().setSpacing(4)

        self.buttonsLayout = QHBoxLayout()
        self.buttonsLayout.setSpacing(4)
        self.layout().addLayout(self.buttonsLayout)

        self.stopAllButton = QPushButton(self)
        self.stopAllButton.setIcon(IconTheme.get("cue-stop"))
        self.stopAllButton.setFocusPolicy(Qt.NoFocus)
        self.stopAllButton.clicked.connect(self.stopAllRequested.emit)
        self.buttonsLayout.addWidget(self.stopAllButton, 3)

        self.clearButton = QPushButton(self)
        self.clearButton.setIcon(IconTheme.get("edit-clear"))
        self.clearButton.setFocusPolicy(Qt.NoFocus)
        self.buttonsLayout.addWidget(self.clearButton, 1)

        self.list = RunningCuesListWidget(
            running_model, cue_model, config, parent=self
        )
        self.clearButton.clicked.connect(self.list.clear_played)
        self.layout().addWidget(self.list)

        self.retranslate()

    def retranslate(self):
        self.stopAllButton.setText(translate("ListLayout", "Stop all"))
        self.stopAllButton.setToolTip(
            translate(
                "ListLayout",
                "Fade out all cues (if they have a fade-out), "
                "press again to stop immediately",
            )
        )
        self.clearButton.setText(translate("ListLayout", "Clear"))
        self.clearButton.setToolTip(
            translate("ListLayout", "Remove the cues that are not playing")
        )
