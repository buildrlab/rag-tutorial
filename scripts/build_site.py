"""Build a copy of the guide that needs no server: any static host can serve the folder it creates.

    python -m scripts.build_site --out dist
"""
import argparse
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPOSITORY = "https://github.com/buildrlab/rag-tutorial"
MARK = ".rag-field-guide-site"


def build(out):
    out = Path(out).resolve()
    if out == ROOT or ROOT.is_relative_to(out) or any(out.is_relative_to(ROOT / name) for name in ("app", "web", "data", "docs", "scripts", "tests", ".git")):
        raise SystemExit("Choose a new folder, such as dist.")
    # Nothing is ever deleted: a folder with other files in it is refused, and a rebuild overwrites in place.
    if out.exists() and any(out.iterdir()) and not (out / MARK).exists():
        raise SystemExit(f"{out} already has files in it that this script did not create.")
    shutil.copytree(ROOT / "web", out, dirs_exist_ok=True)
    (out / MARK).touch()
    (out / ".nojekyll").touch()  # GitHub Pages would otherwise process the files first.
    (out / "data").mkdir(exist_ok=True)
    for name in ("documents.json", "evaluation.json"):
        shutil.copy(ROOT / "data" / name, out / "data" / name)
    (out / "source").mkdir(exist_ok=True)
    for file in [*sorted((ROOT / "app").glob("*.py")), ROOT / "README.md"]:
        if file.stat().st_size:
            shutil.copy(file, out / "source" / (file.name + ".txt"))
    index = out / "index.html"
    index.write_text(index.read_text(encoding="utf-8").replace('<meta charset="UTF-8">', '<meta charset="UTF-8"><meta name="rag-mode" content="static">', 1), encoding="utf-8")
    lessons = out / "lessons.js"
    text = re.sub(r'href="api/source/([\w.]+)"', r'href="source/\1.txt"', lessons.read_text(encoding="utf-8"))
    text = text.replace('href="api/readme"', 'href="source/README.md.txt"').replace('href="docs"', f'href="{REPOSITORY}#explore-the-code"')
    lessons.write_text(text, encoding="utf-8")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", default="dist")
    print(f"Created {build(parser.parse_args().out)}. Try it: python -m http.server --directory <that folder> 8080")
