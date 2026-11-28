"""baseball_dashboard の Streamlit アプリ（起動ファイル）。

起動:
    uv run streamlit run app/streamlit_app.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "app"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bbdash import queries  # noqa: E402

st.set_page_config(page_title="baseball_dashboard", page_icon="⚾", layout="wide")

if not queries.db_exists():
    st.error(
        "データベース（data/baseball.duckdb）がありません。先にデータを取得してください：\n\n"
        "`uv run python scripts/build_season.py 2025`"
    )
    st.stop()

search_page = st.Page("views/search.py", title="選手検索", icon="🔍", url_path="search", default=True)
player_page = st.Page("views/player.py", title="選手詳細", icon="📈", url_path="player")
affiliates_page = st.Page("views/affiliates.py", title="傘下組織", icon="🏟️", url_path="affiliates")

# 選手詳細ページから検索ページへ戻るときに使う
st.session_state["pages"] = {"search": search_page, "player": player_page, "affiliates": affiliates_page}

st.navigation([search_page, player_page, affiliates_page], position="top").run()
