"""
core/config.py - Thread-Safe Configuration Store & Cached Runtime Model Integrity Guard
"""

import copy
import os
import threading
from typing import Callable, Dict, Optional, Tuple


class ConfigStore:
    """
    Thread-safe wrapper around disk configuration loading/saving so concurrent
    Engine threads (main loop, audio callback, UDP reload, tray) never observe
    torn mutations or race on reload.
    """

    def __init__(self, loader: Callable[[], Dict], saver: Callable[[Dict], bool]):
        self._lock = threading.RLock()
        self._loader = loader
        self._saver = saver
        self._cached: Optional[Dict] = None

    def get(self, refresh: bool = False) -> Dict:
        with self._lock:
            if refresh or self._cached is None:
                self._cached = self._loader()
            return copy.deepcopy(self._cached)

    def reload(self) -> Dict:
        return self.get(refresh=True)

    def save(self, cfg: Dict) -> bool:
        with self._lock:
            snap = copy.deepcopy(cfg)
            ok = self._saver(snap)
            if ok:
                self._cached = snap
            return ok

    def update(self, updates: Dict) -> Dict:
        with self._lock:
            current = self.get(refresh=False)
            current.update(updates or {})
            self.save(current)
            return copy.deepcopy(current)

    def invalidate(self) -> None:
        with self._lock:
            self._cached = None


class ModelIntegrityCache:
    """
    Stat-keyed cache around SHA-256 verification of local GGML model binaries.
    Prevents truncated or corrupted model files from reporting as ready while
    keeping repeated runtime existence checks sub-millisecond.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._cache: Dict[str, Tuple[int, int, bool]] = {}

    def verify(
        self,
        model_path: str,
        expected_sha: Optional[str],
        expected_size: Optional[int],
        verifier: Callable[[str, str, Optional[int]], Tuple[bool, str]],
    ) -> bool:
        if not model_path or not os.path.isfile(model_path):
            return False
        try:
            st = os.stat(model_path)
            if st.st_size <= 0:
                return False
            if expected_size is not None and st.st_size != expected_size:
                return False
            if not expected_sha:
                return True

            norm = os.path.normcase(os.path.abspath(model_path))
            sig = (st.st_mtime_ns, st.st_size)
            with self._lock:
                entry = self._cache.get(norm)
                if entry and entry[0] == sig[0] and entry[1] == sig[1]:
                    return entry[2]

            ok, _ = verifier(model_path, expected_sha, expected_size)
            with self._lock:
                self._cache[norm] = (sig[0], sig[1], ok)
            return ok
        except Exception:
            return False

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()
