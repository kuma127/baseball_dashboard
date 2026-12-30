"""選手詳細（軌跡）ページ。URL の ?player_id= で選手を指定する。"""

from __future__ import annotations

import datetime as dt

import pandas as pd
import streamlit as st

from bbdash import queries
from charts import EVENT_LABELS, Metric, statcast_figure, trajectory_figure

BATTING_METRICS = [
    Metric("wrc_plus", "wRC+", ".0f", ref=100),
    Metric("ops_plus", "OPS+", ".0f", ref=100),
    Metric("k_pct_plus", "K%+", ".0f", ref=100, lower_is_better=True),
    Metric("bb_pct_plus", "BB%+", ".0f", ref=100),
    Metric("iso_plus", "ISO+", ".0f", ref=100),
    Metric("woba", "wOBA", ".3f"),
    Metric("ops", "OPS", ".3f"),
    Metric("avg", "打率", ".3f"),
    Metric("obp", "出塁率", ".3f"),
    Metric("slg", "長打率", ".3f"),
    Metric("k_pct", "K%", ".1%", lower_is_better=True),
    Metric("bb_pct", "BB%", ".1%"),
    Metric("whiff_pct", "空振り率", ".1%", lower_is_better=True),
    Metric("iso", "ISO", ".3f"),
    Metric("babip", "BABIP", ".3f"),
]
PITCHING_METRICS = [
    Metric("era_minus", "ERA−", ".0f", ref=100, lower_is_better=True),
    Metric("fip_minus", "FIP−", ".0f", ref=100, lower_is_better=True),
    Metric("k_pct_plus", "K%+", ".0f", ref=100),
    Metric("bb_pct_plus", "BB%+", ".0f", ref=100, lower_is_better=True),
    Metric("k_bb_pct", "K−BB%", ".1%"),
    Metric("era", "防御率", ".2f", lower_is_better=True),
    Metric("fip", "FIP", ".2f", lower_is_better=True),
    Metric("whip", "WHIP", ".2f", lower_is_better=True),
    Metric("k_pct", "K%", ".1%"),
    Metric("bb_pct", "BB%", ".1%", lower_is_better=True),
    Metric("whiff_pct", "空振り率", ".1%"),
    Metric("hr9", "HR/9", ".2f", lower_is_better=True),
    Metric("babip", "被BABIP", ".3f", lower_is_better=True),
]

# Statcast タブの指標（MLB だけ。issue #9）
STATCAST_METRICS = {
    "hitting": [
        Metric("xwoba", "xwOBA", ".3f"),
        Metric("ev_avg", "平均打球速度", ".1f"),
        Metric("ev_max", "最高打球速度", ".1f"),
        Metric("barrel_pct", "Barrel%", ".0%"),
        Metric("xba", "xBA", ".3f"),
        Metric("xslg", "xSLG", ".3f"),
        Metric("xwobacon", "xwOBAcon", ".3f"),
        Metric("whiff_pct", "空振り率", ".1%", lower_is_better=True),
    ],
    "pitching": [
        Metric("xwoba", "被xwOBA", ".3f", lower_is_better=True),
        Metric("whiff_pct", "空振り率", ".1%"),
        Metric("xba", "被xBA", ".3f", lower_is_better=True),
        Metric("xslg", "被xSLG", ".3f", lower_is_better=True),
        Metric("xwobacon", "被xwOBAcon", ".3f", lower_is_better=True),
    ],
}

REHAB_LABEL = {"rehab": "リハビリ", "mixed": "一部リハビリ"}


@st.cache_data(ttl=600)
def load(player_id: int) -> tuple[dict | None, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    return (
        queries.player(player_id),
        queries.batting(player_id),
        queries.pitching(player_id),
        queries.transactions(player_id),
    )


@st.cache_data(ttl=600)
def load_statcast(player_id: int) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    return (
        queries.statcast(player_id, "hitting"),
        queries.statcast(player_id, "pitching"),
        queries.pitch_mix(player_id),
    )


def to_date(value: object) -> dt.date | None:
    if value is None or pd.isna(value):
        return None
    return pd.Timestamp(value).date()


def paren(value: object) -> str:
    return f"（{value}）" if value is not None and pd.notna(value) and value != "" else ""


def add_team_labels(stats: pd.DataFrame) -> pd.DataFrame:
    """階層合算の行に、所属球団名（1球団ならその名前、複数なら「A / B」）を付ける。"""
    teams = (
        stats[stats["grain"] == "team"]
        .groupby(["season", "sport_id"])["team"]
        .agg(lambda s: " / ".join(s))
        .rename("team_label")
    )
    out = stats.merge(teams, on=["season", "sport_id"], how="left")
    out.loc[out["grain"] == "team", "team_label"] = out["team"]
    return out


def stats_table(stats: pd.DataFrame, kind: str, breakdown: bool) -> None:
    """年度×階層の成績表。breakdown=True なら複数球団の内訳行も出す。"""
    if breakdown:
        # 内訳行は、合算行が複数球団のときだけ出す
        multi = stats[(stats["grain"] == "level") & (stats["num_teams"] > 1)][["season", "sport_id"]]
        team_rows = stats[stats["grain"] == "team"].merge(multi, on=["season", "sport_id"])
        rows = pd.concat([stats[stats["grain"] == "level"], team_rows])
    else:
        rows = stats[stats["grain"] == "level"].copy()
    rows = rows.sort_values(["season", "level_rank", "grain"], ascending=[True, True, False])

    is_team = rows["grain"] == "team"
    team_col = [
        f"　└ {t}" if it else (lbl if n == 1 else f"{int(n)}球団（{lbl}）")
        for it, t, lbl, n in zip(is_team, rows["team"], rows["team_label"], rows["num_teams"])
    ]
    base = {
        "年度": rows["season"],
        "階層": rows["level"],
        "チーム": team_col,
        "リーグ": rows["league"],
        "年齢": rows["age"],
        "平均との差": rows["age_vs_lg"],
        "出場": rows["rehab"].map(REHAB_LABEL).fillna(""),
    }
    pct = st.column_config.NumberColumn(format="percent")
    if kind == "batting":
        table = pd.DataFrame(
            base
            | {
                "試合": rows["g"], "打席": rows["pa"], "本塁打": rows["hr"], "盗塁": rows["sb"],
                "打率": rows["avg"], "出塁率": rows["obp"], "長打率": rows["slg"], "OPS": rows["ops"],
                "wOBA": rows["woba"], "ISO": rows["iso"], "BABIP": rows["babip"], "K%": rows["k_pct"], "BB%": rows["bb_pct"],
                "wRC+": rows["wrc_plus"], "OPS+": rows["ops_plus"], "K%+": rows["k_pct_plus"], "BB%+": rows["bb_pct_plus"],
            }
        )
        fmt = {c: st.column_config.NumberColumn(format="%.3f") for c in ["打率", "出塁率", "長打率", "OPS", "wOBA", "ISO", "BABIP"]}
        fmt |= {c: pct for c in ["K%", "BB%"]}
        fmt |= {c: st.column_config.NumberColumn(format="%.0f") for c in ["wRC+", "OPS+", "K%+", "BB%+"]}
    else:
        table = pd.DataFrame(
            base
            | {
                "登板": rows["g"], "先発": rows["gs"], "投球回": rows["ip"], "防御率": rows["era"],
                "FIP": rows["fip"], "WHIP": rows["whip"], "K%": rows["k_pct"], "BB%": rows["bb_pct"],
                "K−BB%": rows["k_bb_pct"], "HR/9": rows["hr9"],
                "ERA−": rows["era_minus"], "FIP−": rows["fip_minus"], "K%+": rows["k_pct_plus"],
            }
        )
        fmt = {c: st.column_config.NumberColumn(format="%.2f") for c in ["防御率", "FIP", "WHIP", "HR/9"]}
        fmt |= {"投球回": st.column_config.NumberColumn(format="%.1f")}
        fmt |= {c: pct for c in ["K%", "BB%", "K−BB%"]}
        fmt |= {c: st.column_config.NumberColumn(format="%.0f") for c in ["ERA−", "FIP−", "K%+"]}
    fmt |= {
        "年度": st.column_config.NumberColumn(format="%d"),
        "平均との差": st.column_config.NumberColumn(format="%+.1f", help="その階層・リーグの平均年齢との差（マイナスほど若い）"),
    }
    st.dataframe(table, hide_index=True, column_config=fmt)


def stats_section(kind: str, stats: pd.DataFrame, events: pd.DataFrame, birth: dt.date | None) -> None:
    metrics = BATTING_METRICS if kind == "batting" else PITCHING_METRICS
    metrics = [m for m in metrics if m.col in stats.columns]  # 作り直す前の DB には新しい指標の列がない
    # 小サンプルの基準は全階層・全年度で共通（issue #11）。ばらつきは主に打席数で決まるため
    volume_col, volume_label, small = ("pa", "打席", 100) if kind == "batting" else ("tbf", "対戦打者", 80)

    c1, c2, c3 = st.columns([2, 2, 3])
    metric = c1.selectbox(
        "指標", metrics, format_func=lambda m: m.label, key=f"metric_{kind}"
    )
    axis = c2.segmented_control(
        "横軸", ["season", "age"], default="season", required=True,
        format_func=lambda a: "年度" if a == "season" else "年齢", key=f"axis_{kind}",
    )
    with c3:
        st.write("")
        show_rehab = st.checkbox("リハビリ出場を表示", value=True, key=f"rehab_{kind}")

    lines = stats[stats["grain"] == "level"]
    theme = getattr(st.context.theme, "type", None) or "light"
    fig = trajectory_figure(
        lines, events, metric,
        volume_col=volume_col, volume_label=volume_label, small_sample=small,
        birth_date=birth, axis=axis, theme=theme, show_rehab=show_rehab,
    )
    st.plotly_chart(fig, theme=None, config={"displayModeBar": False}, key=f"chart_{kind}")
    st.caption(
        f"点の大きさ＝{volume_label}数。{volume_label}が{small}未満の点は薄く表示。"
        "白抜きの点＝リハビリ出場。縦の破線＝トレードなどで球団が変わった日。"
        "点の位置は、同じ年の中では階層が上がるほど右（日付ではないので、破線との前後関係は表の日付で確認）。"
    )

    st.subheader("年度×階層の成績", divider="gray")
    breakdown = st.toggle("複数球団の内訳を表示", key=f"breakdown_{kind}")
    stats_table(stats, kind, breakdown)


def statcast_section(group: str, df: pd.DataFrame, arsenal: pd.DataFrame) -> None:
    """MLB の年度別 Statcast 指標。グラフ、表、投手は球種も出す。"""
    metric = st.selectbox(
        "指標", STATCAST_METRICS[group], format_func=lambda m: m.label, key=f"statcast_metric_{group}", width=300
    )
    if df[metric.col].notna().any():
        theme = getattr(st.context.theme, "type", None) or "light"
        st.plotly_chart(
            statcast_figure(df, metric, theme=theme), theme=None,
            config={"displayModeBar": False}, key=f"statcast_chart_{group}",
        )
    else:
        st.caption("この指標のデータはありません。")

    hit = group == "hitting"
    p = "" if hit else "被"
    cols = {"年度": df["season"], "打席" if hit else "対戦打者": df["volume"]}
    if hit:
        cols |= {"打球": df["bbe"], "平均打球速度": df["ev_avg"], "最高打球速度": df["ev_max"], "Barrel%": df["barrel_pct"]}
    cols |= {f"{p}打率": df["avg"], f"{p}xBA": df["xba"]}
    if hit:
        cols["長打率"] = df["slg"]
    cols |= {f"{p}xSLG": df["xslg"], f"{p}xwOBA": df["xwoba"], f"{p}xwOBAcon": df["xwobacon"], "空振り率": df["whiff_pct"]}
    fmt = {"年度": "%d", "平均打球速度": "%.1f", "最高打球速度": "%.1f", "Barrel%": "percent", "空振り率": "percent"}
    fmt |= {f"{p}{c}": "%.3f" for c in ["打率", "xBA", "長打率", "xSLG", "xwOBA", "xwOBAcon"]}
    st.dataframe(
        pd.DataFrame(cols), hide_index=True,
        column_config={c: st.column_config.NumberColumn(format=f) for c, f in fmt.items() if c in cols},
    )

    if not hit and not arsenal.empty:
        st.markdown("**球種の割合と平均球速（mph）**")
        a = arsenal.assign(cell=[f"{100 * s:.0f}%　{v:.1f}" for s, v in zip(arsenal["pct"], arsenal["speed_avg"])])
        # 通算の投球数が多い球種から並べる
        names = a.groupby("pitch_name")["pitches"].sum().sort_values(ascending=False).index
        table = a.pivot(index="season", columns="pitch_name", values="cell")[list(names)].fillna("")
        st.dataframe(
            table.rename_axis(index="年度", columns=None).reset_index(), hide_index=True,
            column_config={"年度": st.column_config.NumberColumn(format="%d")},
        )


# ---------------------------------------------------------------- ページ本体

raw_id = st.query_params.get("player_id")
if not raw_id or not str(raw_id).isdigit():
    st.info("選手検索ページから選手を選んでください。")
    st.page_link(st.session_state["pages"]["search"], label="選手検索へ", icon="🔍")
    st.stop()

person, batting, pitching, events = load(int(raw_id))
if person is None:
    st.error(f"選手が見つかりません（player_id={raw_id}）。")
    st.stop()

birth = to_date(person.get("birth_date"))
debut = to_date(person.get("mlb_debut"))
today = dt.date.today()
age = today.year - birth.year - ((today.month, today.day) < (birth.month, birth.day)) if birth else None

st.page_link(st.session_state["pages"]["search"], label="選手検索に戻る", icon=":material/arrow_back:")
st.title(person["name"])
facts = [
    person.get("primary_pos") or "-",
    f"{person.get('throws') or '-'}投{person.get('bats') or '-'}打",
    f"{birth:%Y-%m-%d}生（{age}歳）" if birth else None,
    f"{int(person['draft_year'])}年ドラフト" if pd.notna(person.get("draft_year")) else None,
    f"MLB デビュー {debut:%Y-%m-%d}" if debut else "MLB 未デビュー",
]
st.caption("　|　".join(f for f in facts if f))

batting = add_team_labels(batting) if not batting.empty else batting
pitching = add_team_labels(pitching) if not pitching.empty else pitching

# データがある側のタブを出す（二刀流は両方）。投手は投球タブを先にする。
tabs = []
if not batting.empty and batting["pa"].sum() > 0:
    tabs.append(("打撃", "batting", batting))
if not pitching.empty and pitching["tbf"].sum() > 0:
    tabs.append(("投球", "pitching", pitching))
if person.get("primary_pos") == "P":
    tabs.sort(key=lambda t: t[1] != "pitching")

if not tabs:
    st.warning("成績データがありません。")
else:
    *stat_tabs, statcast_tab = st.tabs([t[0] for t in tabs] + ["Statcast"])
    for tab, (_, kind, stats) in zip(stat_tabs, tabs):
        with tab:
            stats_section(kind, stats, events, birth)
    with statcast_tab:
        sc_batting, sc_pitching, arsenal = load_statcast(int(raw_id))
        sections = [("打撃", "hitting", sc_batting), ("投球", "pitching", sc_pitching)]
        if person.get("primary_pos") == "P":
            sections.reverse()
        shown = {"batting": "hitting", "pitching": "pitching"}
        sections = [s for s in sections if not s[2].empty and s[1] in {shown[t[1]] for t in tabs}]
        st.caption(
            "MLB での成績だけが対象です。AAA 以下はデータがありません（空振り率は全階層にあり、打撃・投球のタブで選べます）。"
            "xwOBA などの期待値は MLB Stats API の値で、Baseball Savant とはわずかに異なります。Barrel% は1%単位の概算です。打球速度の単位は mph で、投手の被打球速度は正しい値が取れないため出していません。"
        )
        if not sections:
            st.info("この選手の Statcast のデータはありません。")
        for title, group, df in sections:
            if len(sections) > 1:
                st.subheader(title, divider="gray")
            statcast_section(group, df, arsenal)

st.subheader("移籍・昇格の記録", divider="gray")
if events.empty:
    st.caption("記録はありません。")
else:
    ev = events.copy()
    st.dataframe(
        pd.DataFrame(
            {
                "日付": pd.to_datetime(ev["date"]).dt.strftime("%Y-%m-%d"),
                "種類": ev["event"].map(lambda e: EVENT_LABELS.get(e, e)),
                "移動元": ev["from_team"].fillna("") + ev["from_level"].map(paren),
                "移動先": ev["to_team"].fillna("") + ev["to_level"].map(paren),
                "内容": ev["description"],
            }
        ).iloc[::-1],
        hide_index=True,
    )
