"""Small, inspectable word-budget chunkers. Production needs a model tokenizer."""
import re
import uuid


def windows(text: str, size: int, overlap: int) -> list[str]:
    words = text.split()
    result = []
    for start in range(0, len(words), size - overlap):
        result.append(" ".join(words[start:start + size]))
        if start + size >= len(words):
            break
    return result


def table_chunks(unit: str, size: int, overlap: int) -> list[str]:
    """Give every row of a pipe-separated table its heading, column names and footnotes.

    "14 hours | 470 grams" is useless without the product name and the column headings, so those are
    repeated with each row. A unit with no table, or a row too long for the budget, uses plain windows.
    """
    lines = [line.strip() for line in unit.splitlines() if line.strip()]
    rows = [i for i, line in enumerate(lines) if line.count("|") >= 2]
    if len(rows) < 2 or rows != list(range(rows[0], rows[-1] + 1)):
        return windows(unit, size, overlap)
    before, header, body, after = lines[:rows[0]], lines[rows[0]], lines[rows[0] + 1:rows[-1] + 1], lines[rows[-1] + 1:]
    body = [row for row in body if set(row) - set("|-: ")]  # Markdown's |---|---| rule carries no data
    heading = [line for line in before if line.startswith("#")][-1:]
    prose = [line for line in before if line not in heading]
    notes = " ".join(after)
    kept = max((len("\n".join([*heading, header, row]).split()) for row in body), default=size + 1)
    if kept > size:
        return windows(unit, size, overlap)
    attach = bool(notes) and kept + len(notes.split()) <= size
    result = windows("\n".join([*heading, *prose]), size, overlap) if prose else []
    result += ["\n".join([*heading, header, row] + ([notes] if attach else [])) for row in body]
    if notes and not attach:
        result += windows("\n".join([*heading, notes]), size, overlap)
    return result


def split_text(text: str, strategy="sections", size=100, overlap=15) -> list[str]:
    if not 20 <= size <= 400 or not 0 <= overlap < size:
        raise ValueError("Use 20–400 words with overlap smaller than the chunk size.")
    if strategy == "fixed":
        return windows(text, size, overlap)
    if strategy not in {"sections", "paragraphs", "tables"}:
        raise ValueError("Unknown chunk strategy")
    # Sections deliberately never cross a heading; paragraphs accumulate to a budget.
    units = re.split(r"(?m)(?=^#{1,6} )", text) if strategy != "paragraphs" else re.split(r"\n\s*\n", text)
    chunks, pending = [], ""
    for unit in units:
        unit = unit.strip()
        if not unit:
            continue
        if strategy == "sections":
            chunks.extend(windows(unit, size, overlap))
        elif strategy == "tables":
            chunks.extend(table_chunks(unit, size, overlap))
        elif len((pending + " " + unit).split()) <= size:
            pending = (pending + "\n\n" + unit).strip()
        else:
            if pending:
                chunks.append(pending)
                pending = ""
            pieces = windows(unit, size, overlap)
            chunks.extend(pieces[:-1])
            pending = pieces[-1]
    if pending:
        chunks.append(pending)
    return chunks


def chunk_documents(documents, strategy="sections", size=100, overlap=15):
    result = []
    for doc in documents:
        for number, text in enumerate(split_text(doc["text"], strategy, size, overlap)):
            identity = f'{doc["id"]}:{strategy}:{size}:{overlap}:{number}:{text}'
            result.append({**doc, "id": str(uuid.uuid5(uuid.NAMESPACE_URL, identity)),
                           "document_id": doc["id"], "text": text, "chunk": number + 1,
                           "words": len(text.split())})
    return result
