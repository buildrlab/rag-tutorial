"""Load the sample documents, or a reader's own folder of files."""
import json
import os
from pathlib import Path

from .ingest import extract

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "data/documents.json"
TYPES = {".txt", ".md", ".pdf", ".png", ".jpg", ".jpeg"}
MAX_FILES, MAX_CHARACTERS = 200, 2_000_000


class CorpusError(RuntimeError):
    pass


def load_folder(folder):
    """One document per page, so an answer can point at the page. A bad file is reported, never fatal."""
    documents, skipped, characters = [], [], 0
    files = [f for f in sorted(folder.rglob("*")) if f.is_file() and not any(p.startswith(".") for p in f.relative_to(folder).parts)]
    for number, file in enumerate(files):
        name = file.relative_to(folder).as_posix()
        if number >= MAX_FILES:
            skipped.append({"file": name, "reason": f"Only the first {MAX_FILES} files are read."})
            continue
        if file.suffix.lower() not in TYPES:
            skipped.append({"file": name, "reason": "Not a PDF, PNG, JPEG, TXT or Markdown file."})
            continue
        if not file.resolve().is_relative_to(folder.resolve()):
            skipped.append({"file": name, "reason": "It links to a file outside the folder."})
            continue
        try:
            pages = extract(file.name, file.read_bytes())
        except (ValueError, UnicodeError) as exc:
            skipped.append({"file": name, "reason": "It is not UTF-8 text." if isinstance(exc, UnicodeError) else str(exc)})
            continue
        except Exception:
            skipped.append({"file": name, "reason": "It could not be read. The file may be damaged."})
            continue
        if characters + sum(len(p["text"]) for p in pages) > MAX_CHARACTERS:
            skipped.append({"file": name, "reason": f"The folder is over the {MAX_CHARACTERS:,}-character limit."})
            continue
        for page in pages:
            characters += len(page["text"])
            if page["text"].strip():
                documents.append({"id": name if len(pages) == 1 else f'{name}#page-{page["page"]}', "title": name, "audience": "public", "page": page["page"], "text": page["text"]})
    return documents, skipped


def load_corpus(provider_kind="offline"):
    """Return (documents, details). RAG_CORPUS names a folder, or a JSON file shaped like data/documents.json."""
    setting = os.getenv("RAG_CORPUS", "").strip()
    if not setting:
        return json.loads(SAMPLE.read_text(encoding="utf-8")), {"kind": "sample", "name": "Northstar sample", "skipped": []}
    if provider_kind == "openai" and os.getenv("RAG_ALLOW_HOSTED_CORPUS") != "1":
        raise CorpusError("RAG_CORPUS points at your own files and RAG_PROVIDER=openai would send their text to OpenAI. Set RAG_ALLOW_HOSTED_CORPUS=1 if you want that.")
    path = Path(setting) if Path(setting).is_absolute() else ROOT / setting
    if path.is_dir():
        documents, skipped = load_folder(path)
    elif path.is_file():
        documents, skipped = json.loads(path.read_text(encoding="utf-8")), []
        if not isinstance(documents, list) or not all(isinstance(d, dict) and all(isinstance(d.get(k), str) and d[k] for k in ("id", "title", "text")) for d in documents):
            raise CorpusError(f"{setting} must be a list of documents, each with an id, a title and text.")
        documents = [{"audience": "public", "page": 1, **d} for d in documents]
        if len({d["id"] for d in documents}) != len(documents):
            raise CorpusError(f"{setting} uses the same document id twice.")
    else:
        raise CorpusError(f"RAG_CORPUS is set to {setting}, which does not exist.")
    if not documents:
        reasons = "; ".join(f'{s["file"]}: {s["reason"]}' for s in skipped[:5])
        raise CorpusError(f"No readable text was found in {setting}. " + (reasons or "Add some PDF, TXT or Markdown files."))
    return documents, {"kind": "own", "name": path.name, "skipped": skipped}
