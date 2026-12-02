"""把公开榜单打包在 Pages 项目根路径，保留原有首页和 JSON 下载地址。"""
import argparse
from pathlib import Path
from shutil import copyfile


WEB = Path(__file__).resolve().parents[1] / "web"


def package(destination: Path) -> None:
    board = WEB / "leaderboard"
    destination.mkdir(parents=True, exist_ok=False)
    assets = destination / "assets"
    assets.mkdir()
    for filename, shared in [("index.html", "table-resize.css"), ("app.js", "table-resize.mjs")]:
        copyfile(WEB / "assets" / shared, assets / shared)
        # 本地榜单与 assets 平级。Pages 首页位于项目根目录，assets 在它的下一层。
        source = (board / filename).read_text(encoding="utf-8")
        (destination / filename).write_text(source.replace(f"../assets/{shared}", f"./assets/{shared}"), encoding="utf-8")

    for filename in ["styles.css", "leaderboard_data.json", "model_notes.json"]:
        copyfile(board / filename, destination / filename)
    for pattern in ["*.mjs", "*.png", "*.svg"]:
        for path in board.glob(pattern):
            copyfile(path, destination / path.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="尚不存在的发布目录")
    package(parser.parse_args().destination)
