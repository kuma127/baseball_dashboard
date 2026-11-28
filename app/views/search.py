"""選手検索ページ。名前の部分一致で探し、行を選ぶと選手詳細へ移動する。"""

from __future__ import annotations

import datetime as dt

import pandas as pd
import streamlit as st

from bbdash import queries


@st.cache_data(ttl=600)
def search(text: str) -> pd.DataFrame:
    return queries.search_players(text)


@st.cache_data(ttl=600)
def available_seasons() -> list[int]:
    return queries.seasons()


def age_today(birth: object) -> int | None:
    if birth is None or pd.isna(birth):
        return None
    b = pd.Timestamp(birth).date()
    t = dt.date.today()
    return t.year - b.year - ((t.month, t.day) < (b.month, b.day))


st.title("選手検索")
seasons = available_seasons()
st.caption(f"収録データ: {min(seasons)}〜{max(seasons)}年（MLB・マイナー全階層）" if seasons else "収録データなし")

text = st.text_input(
    "選手名", placeholder="例: Holliday、acuna（アクセント記号は無視して検索します）", label_visibility="collapsed"
)

if len(text.strip()) < 2:
    st.info("選手名を2文字以上入力してください。")
    st.stop()

results = search(text)
if results.empty:
    st.warning(f"「{text}」に一致する選手は見つかりませんでした。")
    st.stop()

table = pd.DataFrame(
    {
        "選手名": results["name"],
        "Pos": results["primary_pos"],
        "投打": results["throws"].fillna("-") + "/" + results["bats"].fillna("-"),
        "年齢": [age_today(b) for b in results["birth_date"]],
        "最新の所属": results["latest_team"] + "（" + results["latest_level"] + "）",
        "最新年度": results["latest_season"],
        "最高階層": results["top_level"],
    }
)

st.caption(f"{len(results)} 人" + ("（上位100人を表示）" if len(results) >= 100 else "") + "　行を選ぶと選手詳細を開きます。")
event = st.dataframe(
    table,
    hide_index=True,
    on_select="rerun",
    selection_mode="single-row",
    column_config={"最新年度": st.column_config.NumberColumn(format="%d")},
    key="search_results",
)

rows = event.selection.rows if event else []
if rows:
    player_id = int(results.iloc[rows[0]]["player_id"])
    st.switch_page(st.session_state["pages"]["player"], query_params={"player_id": str(player_id)})
