"""
ui/hud_base.py - Cross-Platform HUD Interface & State Dataclass
Allows Windows (Win32 layered window), macOS (NSPanel), and Linux (GTK/Qt)
floating status indicators to share a single deterministic engine contract.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Literal, Optional


HUDMode = Literal["idle", "recording", "transcribing", "done"]


@dataclass
class HUDState:
    mode: HUDMode = "idle"
    locked: bool = False
    audio_level: float = 0.0
    custom_text: Optional[str] = None


class AbstractHUD(ABC):
    """Abstract interface implemented by platform-specific floating HUD overlays."""

    @abstractmethod
    def set_state(self, state: str, text: Optional[str] = None, locked: Optional[bool] = None) -> None:
        ...

    @abstractmethod
    def set_audio_level(self, level: float) -> None:
        ...

    @abstractmethod
    def set_visible(self, visible: bool) -> None:
        ...

    @abstractmethod
    def ensure_alive(self) -> None:
        ...

    @abstractmethod
    def close(self) -> None:
        ...
