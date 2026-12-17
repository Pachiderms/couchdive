"""Texte transcrit (pur, sans Whisper) : prompt de vocabulaire, corrections, filtres, score.

- `build_prompt` : `initial_prompt` de Whisper fait du vocabulaire de l'agent ;
- `correct_vocabulary` : remplace un groupe de mots très proche d'un terme connu
  (« exploiteur de chier » → « explorateur de fichiers ») ;
- `is_hallucination` : phrases que Whisper invente sur du bruit, ou écho du prompt ;
- `word_errors` / `word_accuracy` : taux de mots corrects pour `tasks.ps1 stt-test`.
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

# Phrases typiques que Whisper produit sur du silence ou du bruit (sous-titres
# appris sur des vidéos). Comparées après normalisation, en sous-chaîne.
HALLUCINATIONS = (
    "sous-titres realises par",
    "sous-titrage",
    "amara.org",
    "merci d'avoir regarde",
    "abonnez-vous",
    "sous titres",
)

_ELISION = re.compile(r"^((?:[ldjmnstc]|qu|jusqu|lorsqu|puisqu)['’])(.+)$", re.IGNORECASE)
# Mots outils : une fenêtre de correction ne commence jamais par l'un d'eux,
# sinon « les téléchargements » deviendrait « Téléchargements ».
_FUNCTION_WORDS = frozenset(
    "le la les l des de du d un une au aux en et sur dans sous ou a à ce cet cette ces "
    "mon ma mes ton ta tes son sa ses".split())
_EDGE_PUNCT = re.compile(r"^([«\"(\[]*)(.*?)([.,;:!?…»\")\]]*)$")


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def norm(s: str) -> str:
    """Minuscules, apostrophes droites, tirets → espaces, ponctuation retirée."""
    s = s.lower().replace("’", "'").replace("-", " ")
    s = re.sub(r"[^\w' ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def words(s: str) -> list[str]:
    """Mots comparables (accents gardés, élisions séparées : « l'explorateur » → l, explorateur)."""
    return [w for w in re.split(r"[ ']+", norm(s)) if w]


def build_prompt(vocabulary: list[str], intro: str = "Commandes vocales pour Windows") -> str:
    """`initial_prompt` de Whisper : liste de noms, pas de commandes complètes.

    Une liste de noms oriente l'orthographe sans que Whisper puisse « recracher »
    une commande entière sur du bruit (voir `is_hallucination`).
    """
    vocab = [v.strip() for v in vocabulary if v.strip()]
    return f"{intro} : {', '.join(vocab)}." if vocab else ""


def is_hallucination(text: str, prompt: str = "") -> bool:
    """Vrai pour une phrase inventée : sous-titres types, ou écho du prompt (≥ 3 mots)."""
    t = _strip_accents(norm(text))
    if not t:
        return True
    if any(h.replace("-", " ") in t for h in HALLUCINATIONS):
        return True
    if prompt:
        tw = words(text)
        pw = set(words(prompt))
        if len(tw) >= 3 and all(w in pw for w in tw):
            return True
    return False


def collapse_repeats(text: str) -> str:
    """Garde une seule fois une phrase répétée telle quelle (« Qu'est-ce que tu fais ? »
    deux fois de suite) : phrase redite par l'utilisateur ou boucle de Whisper.
    L'agent reçoit ainsi une seule demande."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?…])\s+", text.strip()) if p.strip()]
    if len(parts) < 2:
        return text
    out = [parts[0]]
    for p in parts[1:]:
        if norm(p) != norm(out[-1]):
            out.append(p)
    return " ".join(out) if len(out) < len(parts) else text


def apply_aliases(text: str, aliases: dict[str, str]) -> str:
    """Remplace une réponse **entière** mal comprise (« Allait. » → « Allez »)."""
    key = norm(text)
    for k, v in aliases.items():
        if norm(k) == key:
            return v
    return text


def _split_token(tok: str) -> tuple[str, str, str, str]:
    """(ponctuation avant, élision, mot, ponctuation après)."""
    m = _EDGE_PUNCT.match(tok)
    pre, core, post = (m.group(1), m.group(2), m.group(3)) if m else ("", tok, "")
    e = _ELISION.match(core)
    if e:
        return pre, e.group(1), e.group(2), post
    return pre, "", core, post


def correct_vocabulary(text: str, vocabulary: list[str], threshold: float = 0.8,
                       min_len: int = 6, max_words: int = 4) -> str:
    """Remplace un groupe de 1 à `max_words` mots très proche d'un terme du vocabulaire.

    Prudente : seuls les termes d'au moins `min_len` lettres sont candidats, la
    ressemblance (difflib) doit atteindre `threshold`, et les longueurs doivent
    rester comparables. Les fenêtres les plus longues passent d'abord. L'élision
    (« l' ») et la ponctuation autour sont gardées.
    """
    terms = [(v, norm(v)) for v in vocabulary if len(norm(v).replace(" ", "")) >= min_len]
    if not terms or not text.strip():
        return text
    toks = text.split()
    out: list[str] = []
    i = 0
    while i < len(toks):
        best = None                                   # (ratio, n, terme)
        for n in range(min(max_words, len(toks) - i), 0, -1):
            window = toks[i:i + n]
            pre, eli, first, _ = _split_token(window[0])
            last_post = _split_token(window[-1])[3]
            inner = [_split_token(t) for t in window[1:]]
            if norm(first) in _FUNCTION_WORDS or any(t[1] for t in inner) or (
                    inner and norm(inner[-1][2]) in _FUNCTION_WORDS):
                continue                     # mot outil en tête ou en fin, élision au milieu
            cores = [first] + [t[2] for t in inner]
            cand = norm(" ".join(cores))
            if not cand:
                continue
            for term, tnorm in terms:
                if cand == tnorm:
                    best = best or (1.0, n, None)      # déjà juste : on garde le texte
                    continue
                if not 0.6 <= len(cand) / len(tnorm) <= 1.5 or \
                        abs(n - len(tnorm.split())) > 1:
                    continue
                r = SequenceMatcher(None, cand, tnorm).ratio()
                if r >= threshold and (best is None or r > best[0]):
                    best = (r, n, (pre, eli, term, last_post))
            if best is not None:
                break
        if best is None or best[2] is None:
            n = best[1] if best else 1
            out.extend(toks[i:i + n])
            i += n
            continue
        _, n, (pre, eli, term, post) = best
        out.append(f"{pre}{eli}{term}{post}")
        i += n
    return " ".join(out)


def word_errors(reference: str, hypothesis: str) -> tuple[int, int]:
    """(erreurs, mots de la référence) : distance d'édition sur les mots, sans accents ni casse."""
    ref = [_strip_accents(w) for w in words(reference)]
    hyp = [_strip_accents(w) for w in words(hypothesis)]
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1], len(ref)


def word_accuracy(reference: str, hypothesis: str) -> float:
    """Taux de mots corrects (1 - WER), borné à 0."""
    err, n = word_errors(reference, hypothesis)
    return max(0.0, 1.0 - err / n) if n else (1.0 if not words(hypothesis) else 0.0)
