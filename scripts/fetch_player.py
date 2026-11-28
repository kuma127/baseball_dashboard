"""選手1人分のデータを MLB Stats API から取得し、生データの保存と整形結果の表示を行う。

使い方:
    python3 scripts/fetch_player.py "Jackson Holliday"
    python3 scripts/fetch_player.py 702616

生データは data/raw/players/<player_id>/ に保存する。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bbdash import career, statsapi  # noqa: E402


def resolve_player_id(arg: str) -> int:
    if arg.isdigit():
        return int(arg)
    people = statsapi.search_players(arg)
    if not people:
        sys.exit(f"選手が見つかりません: {arg}")
    if len(people) > 1:
        print("複数の候補があるため、先頭の選手を使います:")
        for p in people:
            print(f"  {p['id']}  {p['fullName']}  {p.get('birthDate')}")
    return people[0]["id"]


def print_table(rows: list[dict], cols: list[str]) -> None:
    if not rows:
        print("  (データなし)")
        return
    widths = {c: max(len(c), *(len(str(r.get(c, ""))) for r in rows)) for c in cols}
    print("  " + "  ".join(c.ljust(widths[c]) for c in cols))
    for r in rows:
        print("  " + "  ".join(str(r.get(c, "")).ljust(widths[c]) for c in cols))


def load_teams(seasons: set[int]) -> career.TeamsBySeason:
    """年度ごとの球団一覧を取得する。過去の年度は変わらないので data/raw/teams/ にキャッシュする。"""
    cache_dir = ROOT / "data" / "raw" / "teams"
    cache_dir.mkdir(parents=True, exist_ok=True)
    out = {}
    for season in sorted(seasons):
        path = cache_dir / f"{season}.json"
        if path.exists():
            teams = json.loads(path.read_text())
        else:
            teams = statsapi.fetch_teams(season)
            path.write_text(json.dumps(teams, ensure_ascii=False))
        out[season] = statsapi.normalize_teams(teams)
    return out


def sort_key(r: dict) -> tuple:
    return (r["season"], statsapi.LEVEL_ORDER[r["sport_id"]], r["team"])


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    player_id = resolve_player_id(sys.argv[1])

    raw = {
        "person": statsapi.fetch_person(player_id),
        "hitting": statsapi.fetch_year_by_year(player_id, "hitting"),
        "pitching": statsapi.fetch_year_by_year(player_id, "pitching"),
        "transactions": statsapi.fetch_transactions(player_id),
    }

    out_dir = ROOT / "data" / "raw" / "players" / str(player_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, body in raw.items():
        (out_dir / f"{name}.json").write_text(json.dumps(body, ensure_ascii=False, indent=2))

    person = statsapi.normalize_person(raw["person"])
    batting = sorted(statsapi.normalize_batting(raw["hitting"]), key=sort_key)
    pitching = sorted(statsapi.normalize_pitching(raw["pitching"]), key=sort_key)
    transactions = statsapi.normalize_transactions(raw["transactions"])

    seasons = {r["season"] for r in batting + pitching}
    seasons |= {int(t["date"][:4]) for t in transactions if t["date"]}
    teams_by_season = load_teams(seasons)
    transactions = career.enrich_transactions(transactions, teams_by_season)
    batting = career.flag_rehab(batting, transactions)
    pitching = career.flag_rehab(pitching, transactions)

    print(f"\n■ 選手: {person}")
    print("\n■ 打撃（年度×階層×チーム）")
    print_table(batting, ["season", "level", "league", "team", "age", "g", "pa", "hr", "bb", "so", "rehab"])
    print("\n■ 投球（年度×階層×チーム）")
    print_table(pitching, ["season", "level", "league", "team", "age", "g", "gs", "outs", "tbf", "so", "bb", "rehab"])
    print("\n■ 移籍・昇格（other 以外）")
    print_table(
        [t for t in transactions if t["event"] != "other"],
        ["date", "event", "from_level", "from_team", "to_level", "to_team"],
    )
    print(f"\n生データの保存先: {out_dir.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
