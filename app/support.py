"""Check each sentence of an answer against the passages it cites. Lexical, inspectable, no model."""
import re

from .providers import terms

NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
WORDS_AS_NUMBERS = {w: str(i) for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())}


def numbers(text):
    found = {n.replace(",", "") for n in NUMBER.findall(text)}
    return found | {WORDS_AS_NUMBERS[w] for w in re.findall(r"[a-z]+", text.lower()) if w in WORDS_AS_NUMBERS}


def sentences(text):
    # A citation written after the full stop ("... 30 days. [1]") belongs to the sentence before it.
    text = re.sub(r"([.!?])((?:\s*\[\d+\])+)", r"\2\1", text)
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if terms(re.sub(r"\[\d+\]", "", s))]


def check_support(answer, evidence):
    """Flag invented numbers, missing citations and sentences that share little wording with their source.

    Passing does not prove a claim: "refunds are never paid" and "refunds are paid" share every word but one.
    """
    result = []
    for sentence in sentences(answer):
        cited = [int(n) for n in re.findall(r"\[(\d+)\]", sentence)]
        claim = re.sub(r"\[\d+\]", "", sentence)
        known = [evidence[n - 1]["text"] for n in cited if 1 <= n <= len(evidence)]
        words, source = set(terms(claim)), " ".join(known)
        missing = sorted(numbers(claim) - numbers(source))
        overlap = len(words & set(terms(source))) / len(words)
        if not cited:
            status, reason = "uncited", "No source is cited for this sentence."
        elif len(known) != len(cited):
            status, reason = "invalid", "It cites a passage that was never supplied."
        elif missing:
            status, reason = "unsupported", "Not in the cited passage: " + ", ".join(missing) + "."
        elif overlap < .5:
            status, reason = "weak", "Most of its words do not appear in the cited passage. Read both."
        else:
            status, reason = "matched", "Its numbers and most of its words appear in the cited passage."
        result.append({"sentence": sentence, "citations": cited, "status": status, "reason": reason, "overlap": round(overlap, 2)})
    return result
