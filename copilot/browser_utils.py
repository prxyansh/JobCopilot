"""Shared Chromium browser path resolution helpers."""

from __future__ import annotations

from pathlib import Path


def find_chromium_executable(default_path: str | None = None) -> str | None:
    """Resolve an available Chromium/Chrome executable, preferring Playwright's default."""
    if default_path and Path(default_path).exists():
        return None  # Let Playwright launch its native configured binary

    cache_roots = [
        Path.home() / "Library" / "Caches" / "ms-playwright",
        Path.home() / ".cache" / "ms-playwright",
    ]
    for root in cache_roots:
        if not root.exists():
            continue
        mac_bins = sorted(
            root.glob(
                "chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
            )
        )
        if mac_bins:
            return str(mac_bins[-1])
        linux_bins = sorted(root.glob("chromium-*/chrome-linux*/chrome"))
        if linux_bins:
            return str(linux_bins[-1])

    sys_chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if sys_chrome.exists():
        return str(sys_chrome)
    return None
