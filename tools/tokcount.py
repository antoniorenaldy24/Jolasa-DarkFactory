#!/usr/bin/env python3
"""Offline token estimator for Qwen-family byte-level BPE (Qwen2/2.5/3.x share one ~151k vocab).

No real tokenizer is available offline here, so this gives three numbers:
  heur  - Qwen pre-tokenizer split (digits split one by one) + per-chunk BPE cost model
  c35   - chars / 3.5  (conservative bound for symbol-heavy markdown)
  c40   - chars / 4.0  (typical English prose ratio)
The budget check uses max(heur, c35) as the conservative estimate.
"""
import math
import re
import sys

L = r"[^\W\d_]"            # letters  (approximates \p{L})
N = r"\d"                  # digits   (approximates \p{N}); Qwen splits digits individually
NONWORD_NO_NL = r"(?:[^\r\n\w]|_)"
NONWORD = r"(?:[^\s\w]|_)"
PAT = re.compile(
    r"(?i:'s|'t|'re|'ve|'m|'ll|'d)"
    rf"|{NONWORD_NO_NL}?{L}+"
    rf"|{N}"
    rf"| ?{NONWORD}+[\r\n]*"
    r"|\s*[\r\n]+"
    r"|\s+(?!\S)"
    r"|\s+"
)


def chunk_cost(ch: str) -> float:
    letters = re.sub(r"[^A-Za-zÀ-￿]", "", ch)
    if re.fullmatch(rf"{NONWORD_NO_NL}?{L}+", ch):
        lead = ch[0] if not re.match(L, ch[0]) else ""
        n = len(letters)
        base = 1 if n <= 8 else (2 if n <= 13 else 3)
        if letters.isupper() and n >= 5:
            base += 1                      # ALL-CAPS identifiers fragment more
        if lead and lead != " ":
            base += 1                      # `x  /x  _X  .x  -x usually split off
        return base
    if re.fullmatch(N, ch):
        return 1
    if ch.strip() == "":
        return 1
    sym = ch.strip()
    ascii_part = sum(1 for c in sym if ord(c) < 128)
    uni_part = len(sym) - ascii_part
    return math.ceil(ascii_part / 2) + 1.5 * uni_part


def estimate(text: str) -> dict:
    chunks = PAT.findall(text)
    heur = sum(chunk_cost(c) for c in chunks)
    chars = len(text)
    return {
        "chars": chars,
        "words": len(text.split()),
        "lines": text.count("\n") + (0 if text.endswith("\n") else 1),
        "chunks": len(chunks),
        "heur": round(heur),
        "c35": round(chars / 3.5),
        "c40": round(chars / 4.0),
        "conservative": round(max(heur, chars / 3.5)),
    }


if __name__ == "__main__":
    for path in sys.argv[1:]:
        with open(path, encoding="utf-8") as fh:
            r = estimate(fh.read())
        print(f"{path}\t" + "\t".join(f"{k}={v}" for k, v in r.items()))


def chunk_cost_mid(ch: str) -> float:
    """Central estimate: assumes a code-heavy 151k vocab (common words, CAPS keywords, _ident, .ext merge)."""
    if re.fullmatch(rf"{NONWORD_NO_NL}?{L}+", ch):
        lead = ch[0] if not re.match(L, ch[0]) else ""
        word = ch[1:] if lead else ch
        n = len(word)
        if word.isupper():
            base = 1 if n <= 6 else (2 if n <= 10 else 3)
        else:
            base = 1 if n <= 10 else 2
        if lead and lead not in " _.":
            base += 1
        return base
    if re.fullmatch(N, ch) or ch.strip() == "":
        return 1
    sym = ch.strip()
    ascii_part = sum(1 for c in sym if ord(c) < 128)
    return math.ceil(ascii_part / 2) + (len(sym) - ascii_part)


def estimate_mid(text: str) -> int:
    return round(sum(chunk_cost_mid(c) for c in PAT.findall(text)))
