# This file is part of Linux Show Player
#
# Copyright 2026 Francesco Ceruti <ceppofrancy@gmail.com>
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

"""Play a cue, optionally louder (Ctrl) or quieter (Shift) for this run only."""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

from lisp.backend.audio_utils import MAX_VOLUME, db_to_linear
from lisp.cues.cue import CueState

GAIN_BOOST = db_to_linear(8, min_db_zero=False)
GAIN_CUT = db_to_linear(-12, min_db_zero=False)

# cue.id -> (restore callback, original volume)
_volume_restorers = {}


def execute_cue_with_modifiers(cue):
    """Execute the cue; when starting it, honour Ctrl/Shift volume changes."""
    multiplier = 1
    if not cue.state & CueState.IsRunning:
        multiplier = activation_volume_multiplier()

    if multiplier != 1:
        _prepare_temporary_volume_override(cue, multiplier)

    cue.execute()


def activation_volume_multiplier():
    modifiers = QApplication.keyboardModifiers()
    ctrl = modifiers & Qt.ControlModifier
    shift = modifiers & Qt.ShiftModifier

    if ctrl and not shift:
        return GAIN_BOOST
    if shift and not ctrl:
        return GAIN_CUT

    return 1


def _prepare_temporary_volume_override(cue, multiplier):
    volume = _cue_volume_element(cue)
    if volume is None:
        return

    current_volume = getattr(volume, "volume", None)
    if current_volume is None:
        return

    target_volume = max(0, min(MAX_VOLUME, current_volume * multiplier))
    if target_volume == current_volume:
        return

    _restore_cue_volume(cue)

    volume.volume = target_volume
    volume.live_volume = target_volume

    def restore(*_):
        _restore_cue_volume(cue)

    _volume_restorers[cue.id] = (restore, current_volume)
    cue.stopped.connect(restore)
    cue.interrupted.connect(restore)
    cue.end.connect(restore)
    cue.error.connect(restore)


def _restore_cue_volume(cue):
    restore_data = _volume_restorers.pop(cue.id, None)
    if restore_data is None:
        return

    restore, original_volume = restore_data
    cue.stopped.disconnect(restore)
    cue.interrupted.disconnect(restore)
    cue.end.disconnect(restore)
    cue.error.disconnect(restore)

    volume = _cue_volume_element(cue)
    if volume is not None:
        volume.volume = original_volume


def _cue_volume_element(cue):
    media = getattr(cue, "media", None)
    if media is None:
        return None

    return media.element("Volume")
