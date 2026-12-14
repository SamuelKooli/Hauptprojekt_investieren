"""Small text helpers for ranking real provider results and suggesting typos."""

import re
import unicodedata


def search_text(text):
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return " ".join("".join(character for character in decomposed
                            if not unicodedata.combining(character)).split())


def one_edit_apart(first, second):
    """Accept one insertion, deletion, substitution or adjacent letter swap."""
    if first == second or abs(len(first) - len(second)) > 1:
        return False
    if len(first) == len(second):
        different = [index for index in range(len(first)) if first[index] != second[index]]
        if len(different) == 1:
            return True
        return (len(different) == 2 and different[1] == different[0] + 1
                and first[different[0]] == second[different[1]]
                and first[different[1]] == second[different[0]])
    shorter, longer = sorted((first, second), key=len)
    index = next((index for index in range(len(shorter)) if shorter[index] != longer[index]), len(shorter))
    return shorter[index:] == longer[index + 1:]


def matched_word(result, query):
    """Return the provider's actual spelling, retaining accents and capitalization."""
    if not 4 <= len(query) <= 32:
        return None
    words = [result["name"], *re.findall(r"\w+", result["name"])]
    return next((word for word in words if one_edit_apart(query, search_text(word))), None)


def search_rank(result, query):
    symbol, name = search_text(result["symbol"]), search_text(result["name"])
    if symbol == query:
        return 0
    if name == query:
        return 1
    if symbol.startswith(query) or name.startswith(query):
        return 2
    if any(word.startswith(query) for word in re.findall(r"\w+", name)):
        return 3
    if matched_word(result, query):
        return 4
    return 5


def swap_queries(query):
    """Probe a bounded set of adjacent swaps; no company aliases are hardcoded."""
    if not 4 <= len(query) <= 32:
        return []
    variants = []
    for index in range(len(query) - 1):
        left, right = query[index:index + 2]
        if not left.isalpha() or not right.isalpha() or left.casefold() == right.casefold():
            continue
        variant = query[:index] + right + left + query[index + 2:]
        if variant not in variants:
            variants.append(variant)
        if len(variants) == 12:
            break
    return variants
