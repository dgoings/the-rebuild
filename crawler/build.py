"""Copies the engine modules the crawl needs into crawler/src/rebuild/ (git-ignored) so the Python Worker can import
them. Run before `wrangler deploy` in this folder:

    python3 crawler/build.py && cd crawler && npx wrangler deploy --env staging"""
import os
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULES = ("__init__", "crawler", "market", "market_store", "league", "trade_history", "values")


def main():
    out = os.path.join(ROOT, "crawler", "src", "rebuild")
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    for name in MODULES:
        shutil.copy(os.path.join(ROOT, "rebuild", f"{name}.py"), os.path.join(out, f"{name}.py"))
    print(f"copied {len(MODULES)} modules to {out}")


if __name__ == "__main__":
    main()
