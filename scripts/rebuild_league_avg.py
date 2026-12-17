"""保存済みの成績から、リーグ平均（wOBA の重みを含む）と指標ビューを作り直す。API には問い合わせない。

リーグ平均や wOBA・wRC+ の計算方法を変えたときに使う。1年度あたり1秒もかからない。

使い方:
    uv run python scripts/rebuild_league_avg.py            # DB にあるすべての年度
    uv run python scripts/rebuild_league_avg.py 2021 2022  # 指定した年度だけ
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bbdash import db  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("seasons", type=int, nargs="*", help="作り直す年度（省略するとすべて）")
    parser.add_argument("--db", type=Path, default=db.DEFAULT_DB_PATH, help="DuckDB ファイルのパス")
    args = parser.parse_args()

    con = db.connect(args.db)
    try:
        seasons = args.seasons or [r[0] for r in con.execute("SELECT DISTINCT season FROM teams ORDER BY season").fetchall()]
        for season in seasons:
            db.rebuild_league_avg(con, season)
            n = con.execute("SELECT count(*) FROM league_avg_batting WHERE season = ?", [season]).fetchone()[0]
            print(f"{season}: リーグ {n} 件")
        db.create_views(con)
        print("指標ビューを作り直しました")
    finally:
        con.close()


if __name__ == "__main__":
    main()
