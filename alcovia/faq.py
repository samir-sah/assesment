"""Deterministic question matching over the supplied FAQ records."""

from datetime import date
import re

from .time_utils import parse_date


_STOP_WORDS = {
    "a", "an", "and", "are", "can", "do", "does", "for", "i", "in", "is",
    "it", "my", "of", "on", "the", "to", "what", "when", "where", "who",
    "how", "be", "there", "if", "me", "get",
}
_GENERIC = {"session", "student", "coach", "mentor", "programme", "app", "progress", "policy"}
# Simple word normalization so everyday phrasing ("missed", "paused", "program", "privacy")
# still finds the right FAQ without pulling in fuzzy matching or guesswork.
_FORMS = {
    "sessions": "session", "students": "student", "coaches": "coach",
    "mentors": "mentor", "workshops": "workshop", "applications": "application",
    "rescheduling": "reschedule", "rescheduled": "reschedule",
    "tracked": "track", "tracking": "track", "methods": "method",
    "paused": "pause", "pausing": "pause",
    "program": "programme", "programs": "programme",
    "misses": "miss", "missed": "miss", "missing": "miss",
    "installment": "instalment", "installments": "instalment",
    "refunds": "refund", "discounts": "discount", "escalations": "escalation",
    "parents": "parent", "roadmaps": "roadmap", "certificates": "certificate",
    "hours": "hour", "minutes": "minute", "payments": "payment", "reports": "report",
    "downloads": "download", "downloading": "download",
    "contacts": "contact", "changes": "change", "changing": "change",
    "protects": "protect", "protected": "protect", "protection": "protect",
    "breaks": "break", "privacy": "protect",
}


def _words(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[^\W_]+", text.casefold()))


def _terms(words: tuple[str, ...]) -> set[str]:
    return {_FORMS.get(word, word) for word in words if word not in _STOP_WORDS}


def search_faqs(records: list[dict], query: str, *, as_of: date) -> list[dict]:
    """Return dated matches from the records supplied for this search."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Query must be a nonempty string")
    words = _words(query)
    terms = _terms(words)
    specific_terms = terms - _GENERIC
    # A lone generic word like "session" or "policy" is too vague to answer safely.
    if not terms or len(terms) == 1 and terms <= _GENERIC:
        return []

    # Group repeated questions together so we can pick the newest updated_at version
    # (e.g. F017 over F002 for rescheduling, and F018 over F003 for refunds).
    versions = {}
    for record in records:
        question, answer, faq_id = (record.get(key) for key in ("question", "answer", "faq_id"))
        if not all(isinstance(value, str) and value.strip() for value in (question, answer, faq_id)):
            continue
        try:
            updated = parse_date(record.get("updated_at"))
        except ValueError:
            continue
        if updated > as_of:
            continue
        key = _words(question)
        versions.setdefault(key, []).append((updated, record))

    matches = []
    for question_words, entries in versions.items():
        latest = max(updated for updated, _ in entries)
        current = [record for updated, record in entries if updated == latest]
        # If two versions share the exact same latest date with different answers,
        # skip the question rather than picking one arbitrarily.
        if len({record["answer"] for record in current}) != 1:
            continue
        record = min(current, key=lambda row: row["faq_id"])
        question_terms = _terms(question_words)
        shared = terms & question_terms
        if not shared:
            continue
        # When the query includes specific words (like "reschedule" in "reschedule policy"),
        # require them to match so generic words don't drag in unrelated FAQs. If the query
        # is only generic words (like "mentor session"), match across those terms instead.
        if specific_terms:
            shared_specific = specific_terms & question_terms
            if not shared_specific:
                continue
            if len(specific_terms) > 1 and (
                len(shared_specific) < 2 or len(shared_specific) / len(specific_terms) < 0.6
            ):
                continue
        elif len(terms) > 1 and (len(shared) < 2 or len(shared) / len(terms) < 0.6):
            continue
        # Prefer exact question matches, then highest query/question overlap, then newest date.
        rank = (
            question_words != words,
            -len(shared) / len(terms),
            -len(shared) / len(question_terms),
            -latest.toordinal(),
            record["faq_id"],
        )
        result = {key: record[key] for key in ("faq_id", "question", "answer", "updated_at")}
        matches.append((rank, result))
    return [result for _, result in sorted(matches, key=lambda item: item[0])]
