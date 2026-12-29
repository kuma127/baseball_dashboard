"""傘下組織ページ。マイナー球団がどの MLB 球団の傘下にいるかを年度ごとに確認する。"""

from __future__ import annotations

import unicodedata

import pandas as pd
import streamlit as st

from bbdash import queries

MINOR_LEVELS = ["AAA", "AA", "A+", "A", "A-", "Rk"]  # A-（Short-Season A）は2020年まで
DIVISION_ORDER = [
    "American League East", "American League Central", "American League West",
    "National League East", "National League Central", "National League West",
]
CHANGE_LABEL = {"changed": "変更", "new": "新規", "removed": "なくなった"}


def division_label(name: object) -> str:
    """"American League East" → "AL 東地区" """
    if not isinstance(name, str):
        return "-"
    league = "AL" if name.startswith("American") else "NL" if name.startswith("National") else name
    area = {"East": "東地区", "Central": "中地区", "West": "西地区"}.get(name.split()[-1], "")
    return f"{league} {area}".strip()


def normalize(text: object) -> str:
    """検索用に小文字化し、アクセント記号を外す。"""
    s = unicodedata.normalize("NFKD", str(text or "")).lower()
    return "".join(c for c in s if not unicodedata.combining(c))


@st.cache_data(ttl=600)
def load(season: int) -> tuple[pd.DataFrame, pd.DataFrame | None]:
    return queries.affiliates(season), queries.affiliate_changes(season)


@st.cache_data(ttl=600)
def available_seasons() -> list[int]:
    return queries.seasons()


st.title("傘下組織")
st.caption("マイナー球団が、どの MLB 球団の傘下にいるか。傘下の関係や球団名は年度によって変わります。")

seasons = available_seasons()
season = st.segmented_control(
    "年度", seasons, default=max(seasons), required=True, format_func=lambda y: f"{y}年", key="aff_season"
)
teams, changes = load(season)
mlb = teams[teams["sport_id"] == 1].copy()
minors = teams[teams["sport_id"] != 1].copy()

tab_clubs, tab_search, tab_changes = st.tabs(["球団別一覧", "マイナー球団から探す", "前年度からの変更"])

# ---------------------------------------------------------------- 球団別一覧
with tab_clubs:
    grouped = (
        minors.groupby(["parent_id", "level"])["name"].agg(lambda s: " / ".join(sorted(s))).unstack("level")
    )
    mlb["div_order"] = mlb["parent_division"].map({d: i for i, d in enumerate(DIVISION_ORDER)})
    mlb = mlb.sort_values(["div_order", "name"])
    table = pd.DataFrame(
        {
            "地区": mlb["parent_division"].map(division_label).values,
            "MLB 球団": mlb["name"].values,
        }
        | {lv: grouped.reindex(mlb["team_id"])[lv].fillna("").values for lv in MINOR_LEVELS if lv in grouped}
    )
    st.dataframe(
        table,
        hide_index=True,
        height=35 * (len(table) + 1) + 3,
        column_config={
            "Rk": st.column_config.TextColumn("Rk", help="ルーキーリーグ（FCL / ACL / DSL など）。複数ある球団が多い"),
            "A-": st.column_config.TextColumn("A-", help="Short-Season A（2020年まで）"),
        },
    )

    st.subheader("球団の詳細", divider="gray")
    club = st.selectbox(
        "MLB 球団", mlb["name"].tolist(), index=None, placeholder="球団を選ぶと、傘下球団の所在地や球場を表示します",
        label_visibility="collapsed", key="aff_club",
    )
    if club:
        row = mlb[mlb["name"] == club].iloc[0]
        st.caption(f"{division_label(row['parent_division'])}　|　本拠地 {row['location']}（{row['venue']}）")
        detail = teams[(teams["parent"] == club) & (teams["sport_id"] != 1)].sort_values(
            ["level_rank", "name"], ascending=[False, True]
        )
        st.dataframe(
            pd.DataFrame(
                {
                    "階層": detail["level"],
                    "球団": detail["name"],
                    "リーグ": detail["league"],
                    "所在地": detail["location"],
                    "球場": detail["venue"],
                }
            ),
            hide_index=True,
        )

# ---------------------------------------------------------------- マイナー球団から探す
with tab_search:
    text = st.text_input(
        "球団名・所在地・親球団で絞り込む", placeholder="例: Norfolk、Durham、Yankees",
        key="aff_search",
    )
    found = minors.copy()
    if text.strip():
        q = normalize(text.strip())
        hay = (found["name"].map(normalize) + " " + found["location"].map(normalize) + " " + found["parent"].map(normalize))
        found = found[hay.str.contains(q, regex=False)]
    found = found.sort_values(["level_rank", "name"], ascending=[False, True])
    st.caption(f"{len(found)} 球団")
    st.dataframe(
        pd.DataFrame(
            {
                "球団": found["name"],
                "階層": found["level"],
                "リーグ": found["league"],
                "所在地": found["location"],
                "親球団": found["parent"],
                "地区": found["parent_division"].map(division_label),
            }
        ),
        hide_index=True,
    )

# ---------------------------------------------------------------- 前年度からの変更
with tab_changes:
    if changes is None:
        st.info(f"{season - 1}年の球団一覧がデータベースにないため、比較できません。")
    elif changes.empty:
        st.success(f"{season - 1}年からの変更はありません。")
    else:
        # 親球団がない球団（ドミニカン・サマーリーグの合同チームなど）
        changes = changes.fillna({"parent": "（親球団なし）", "parent_prev": "（親球団なし）"})

        def describe(r: pd.Series) -> str:
            if r["change"] == "new":
                return f"新たに {r['parent']} の傘下（{r['level']}）"
            if r["change"] == "removed":
                return f"{r['parent_prev']} の傘下（{r['level_prev']}）から外れた"
            parts = []
            if r["name"] != r["name_prev"]:
                parts.append(f"球団名 {r['name_prev']} → {r['name']}")
            if r["parent"] != r["parent_prev"]:
                parts.append(f"親球団 {r['parent_prev']} → {r['parent']}")
            if r["level"] != r["level_prev"]:
                parts.append(f"階層 {r['level_prev']} → {r['level']}")
            return "、".join(parts)

        st.caption(f"{season - 1}年 → {season}年　{len(changes)} 件")
        st.dataframe(
            pd.DataFrame(
                {
                    "種類": changes["change"].map(CHANGE_LABEL),
                    "球団": changes["name"].fillna(changes["name_prev"]),
                    "階層": changes["level"].fillna(changes["level_prev"]),
                    "内容": changes.apply(describe, axis=1),
                }
            ),
            hide_index=True,
        )
