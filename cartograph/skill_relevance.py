"""Conservative, metadata-only discovery evidence; never activation or authority."""
from __future__ import annotations

import math
import re
from collections import Counter

ALGORITHM_VERSION = "metadata-intent-paired-v2"
_STOP = set("a an and are as at be by can do for from how i in is it me my of on or our that the this to use using want what when which with you your skill skills find help existing new task work improve while should need only first".split())
_GENERIC = set("code context data evidence file local model preserve project source system tool".split())
_NORMAL = {"reviews": "review", "reviewing": "review", "edits": "edit", "editing": "edit",
           "revising": "revise", "preserving": "preserve", "preservation": "preserve",
           "manuscripts": "manuscript", "graphs": "graph", "tests": "test",
           "deploying": "deploy", "deployment": "deploy", "applications": "application"}


def tokens(text: str) -> set[str]:
    return {_NORMAL.get(word, word) for word in re.findall(r"[a-z][a-z0-9]*", text.lower())
            if word not in _STOP}


def rank_metadata(query: str, metadata: list[dict]) -> list[tuple[float, list[str]]]:
    """Scores align to metadata; zero means insufficient applicability evidence.

    Exact names and paired name terms express intent. Description matches need
    multiple distinctive terms. Domain gates precede both paths. Instructions,
    references, paths, and allowed-tools never influence applicability.
    """
    query_terms = tokens(query)
    documents = [tokens(meta["name"] + " " + meta["description"]) for meta in metadata]
    counts = Counter(term for document in documents for term in document)
    weights = {term: 1 + math.log((len(documents) + 1) / (count + 1))
               for term, count in counts.items()}
    result = []
    for meta, document in zip(metadata, documents):
        name = meta["name"].lower()
        name_terms = tokens(name)
        exact = query.strip().lower() == name or ("-" in name and bool(
            re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", query.lower())))
        # A leading platform description is stronger evidence than incidental
        # mentions in examples or tool names. Exact requests remain discoverable.
        scope = tokens(name + " " + meta["description"].split(".", 1)[0])
        platforms = {"azure", "aks", "entra", "foundry", "airunway", "appinsights"}
        if not exact and scope & platforms and not query_terms & platforms:
            result.append((0, ["platform_context_required"]))
            continue
        if not exact and "manuscript" in scope and "manuscript" not in query_terms:
            result.append((0, ["manuscript_context_required"]))
            continue
        if not exact and "review" in name_terms and "review" not in query_terms:
            result.append((0, ["review_intent_required"]))
            continue
        overlap = query_terms & document
        named = query_terms & name_terms
        distinctive = overlap - _GENERIC
        name_intent = len(named) >= 2 and named == name_terms
        # IDF is weak evidence in tiny catalogs. A task mostly covered by two
        # distinctive metadata terms is independently sufficient (e.g. retry
        # timeout), without promoting isolated generic words such as code.
        coverage = len(distinctive) / max(len(query_terms), 1)
        description_intent = len(distinctive) >= 2 and (
            sum(weights[t] for t in distinctive) >= 3.5 or coverage >= 0.75)
        if not (exact or name_intent or description_intent):
            result.append((0, ["insufficient_distinctive_evidence"]))
            continue
        evidence = ["exact_name"] if exact else (["name_intent"] if name_intent else ["distinctive_metadata"])
        evidence.append("matched_terms:" + ",".join(sorted(overlap)[:12]))
        score = (100 if exact else 30 if name_intent else 0) + sum(weights[t] for t in overlap) + 3 * len(named)
        result.append((round(score, 4), evidence))
    return result
