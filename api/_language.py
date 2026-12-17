"""Identify form fields that still need an English rendering for review."""
import re

# Latin names with accents and Greek scientific symbols remain valid.
_NON_ENGLISH = re.compile(r"[\u0400-\u052f\u0590-\u06ff\u0900-\u0e7f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def needs_english(value):
    return isinstance(value, str) and bool(_NON_ENGLISH.search(value))


def english_review_fields(data):
    """Yield (path, owning object, key) only for form values, never metadata."""
    for key in ('title_of_invention', 'abstract_text'):
        if needs_english(data.get(key)):
            yield key, data, key
    priority = data.get('priority_details') or {}
    for key in ('applicant_name', 'title'):
        if needs_english(priority.get(key)):
            yield 'priority_details.' + key, priority, key
    for kind in ('applicants', 'inventors'):
        for index, person in enumerate(data.get(kind) or []):
            for key in ('name', 'address', 'nationality', 'country_of_residence'):
                if needs_english(person.get(key)):
                    yield f'{kind}.{index}.{key}', person, key
