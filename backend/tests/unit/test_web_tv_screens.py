"""The TV screens are the same in the backend (tv.service.SCREENS), the portal's labels
(web/src/tv/display.ts SCREEN_LABELS), the TV page (pages/TvDisplay.tsx) and the installed
«SMTrading TV» app (tvapp/TvApp.tsx): a screen added on one side only would show a blank TV."""
import re
from pathlib import Path

import pytest

from smtrading.tv.models import SCREEN_KEYS
from smtrading.tv.service import SCREENS

WEB_SRC = Path(__file__).resolve().parents[3] / "web" / "src"


@pytest.mark.skipif(not WEB_SRC.is_dir(), reason="web/src not in this checkout")
def test_tv_screens_match_between_backend_portal_page_and_app():
    assert tuple(SCREENS) == SCREEN_KEYS
    display = (WEB_SRC / "tv" / "display.ts").read_text(encoding="utf-8")
    block = display.split("SCREEN_LABELS", 1)[1].split("};", 1)[0]
    labels = dict(re.findall(r'(\w+):\s*"([^"]+)"', block))
    assert labels == SCREENS
    for page in ("pages/TvDisplay.tsx", "tvapp/TvApp.tsx"):
        text = (WEB_SRC / page).read_text(encoding="utf-8")
        shown = set(re.findall(r'shown === "(\w+)"', text))
        assert shown == set(SCREENS), page
