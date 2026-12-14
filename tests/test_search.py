"""Check relevance while retaining real provider listings and display metadata."""

import unittest
from unittest.mock import patch

import server
from search_matching import one_edit_apart, swap_queries


def stock(symbol, name, quote_type="EQUITY"):
    return {"symbol": symbol, "longname": name, "exchDisp": "Provider exchange", "quoteType": quote_type}


def symbols(quotes, query=""):
    return [result["symbol"] for result in server.normalize_search({"quotes": quotes}, query)]


class SearchRankingTests(unittest.TestCase):
    def test_exact_ticker_is_found_before_the_eight_result_limit(self):
        quotes = [stock(f"OTHER{index}", "Other company") for index in range(12)]
        quotes.append(stock("TSLA", "Tesla, Inc."))
        results = symbols(quotes, " tsla ")
        self.assertEqual(len(results), 8)
        self.assertEqual(results, ["TSLA"] + [f"OTHER{index}" for index in range(7)])

    def test_exact_exchange_suffix_ticker_precedes_other_listings(self):
        quotes = [stock("TSLA", "Tesla, Inc."), stock("TSLA.TOX", "Other listing"),
                  stock("TL0.DE", "Tesla, Inc."), stock("TSLA.TO", "Tesla, Inc.")]
        self.assertEqual(symbols(quotes, "TSLA.TO"), ["TSLA.TO", "TSLA.TOX", "TSLA", "TL0.DE"])

    def test_exact_company_name_beats_prefixes_with_accents_ignored(self):
        quotes = [stock("GROUP", "The Nestlé Group"), stock("NESN.SW", "Nestlé S.A."),
                  stock("EXACT", "Nestlé"), stock("NESTLE", "Different company")]
        self.assertEqual(symbols(quotes, "NÉSTLE"), ["NESTLE", "EXACT", "NESN.SW", "GROUP"])
        result = server.normalize_search({"quotes": quotes}, "nestle")[2]
        self.assertEqual(result["name"], "Nestlé S.A.")
        self.assertEqual(result["exchange"], "Provider exchange")

    def test_prefix_and_word_start_matches_keep_provider_order_for_ties(self):
        quotes = [stock("A", "Other company"), stock("B", "The Micro Company"),
                  stock("C", "Microsoft"), stock("D", "Microchip Technology"),
                  stock("MICROX", "Different name"), stock("E", "Acme-Micro Group")]
        self.assertEqual(symbols(quotes, "micro"), ["C", "D", "MICROX", "B", "E", "A"])

    def test_deduplication_and_equity_filter_run_before_ranking(self):
        quotes = [stock("TESLA", "Fund", "ETF"), stock("BTC-USD", "Tesla", "CRYPTOCURRENCY"),
                  stock("INVALID/URL", "Tesla"), stock("TSLA", "Tesla, Inc."),
                  stock("TSLA", "Duplicate provider entry"), stock("TL0.DE", "Tesla, Inc.")]
        self.assertEqual(symbols(quotes, "tesla"), ["TSLA", "TL0.DE"])
        self.assertEqual(symbols(quotes), ["TSLA", "TL0.DE"])


class TypoSearchTests(unittest.TestCase):
    def setUp(self):
        with server.SEARCH_LOCK:
            server.SEARCH_CACHE.clear()

    def test_one_edit_recognizes_swaps_missing_extra_and_replaced_letters(self):
        for first, second in [("telsa", "tesla"), ("applle", "apple"), ("aple", "apple"), ("teslo", "tesla")]:
            with self.subTest(first=first):
                self.assertTrue(one_edit_apart(first, second))
        for first, second in [("apple", "apple"), ("apple", "axxxe"), ("abc", "abcdef")]:
            self.assertFalse(one_edit_apart(first, second))

    def test_all_six_cold_typos_return_real_provider_listings_with_provenance(self):
        examples = [
            ("Telsa", "TSLA", "Tesla, Inc.", "Tesla", True),
            ("Nivdia", "NVDA", "NVIDIA Corporation", "Nvidia", False),
            ("Mcirosoft", "MSFT", "Microsoft Corporation", "Microsoft", False),
            ("Googel", "GOOG", "Alphabet Inc.", "Google", False),
            ("Applle", "AAPL", "Apple Inc.", "Apple", True),
            ("Netsle", "NESN.SW", "Nestlé S.A.", "Nestlé", True),
        ]
        for query, symbol, name, correction, native in examples:
            with self.subTest(query=query):
                with server.SEARCH_LOCK:
                    server.SEARCH_CACHE.clear()
                calls = []

                def provider(candidate, fuzzy, deadline):
                    calls.append((candidate, fuzzy))
                    if fuzzy and candidate == query:
                        quotes = [stock("ZZZ", "Unrelated Industries")]
                        if native:
                            quotes.append(stock(symbol, name))
                        return {"quotes": quotes}
                    if not fuzzy and candidate == correction:
                        return {"quotes": [stock(symbol, name)]}
                    return {"quotes": []}

                with patch.object(server, "fetch_search_response", side_effect=provider):
                    result = server.search_stocks(query)
                self.assertEqual(result[0]["symbol"], symbol)
                self.assertEqual(result[0]["name"], name)
                self.assertEqual(result[0]["matchedQuery"], correction)
                self.assertTrue(all(item["symbol"] in {symbol, "ZZZ"} for item in result))
                self.assertEqual(calls[0], (query, True))
                self.assertLessEqual(len(calls), 13)
                if native:
                    self.assertEqual(len(calls), 1)

    def test_literal_correction_cache_never_inherits_original_typo_label(self):
        for typo, correct, symbol, name in [("Googel", "Google", "GOOG", "Alphabet Inc."),
                                             ("Nivdia", "NVIDIA", "NVDA", "NVIDIA Corporation")]:
            def provider(candidate, fuzzy, deadline):
                return {"quotes": [stock(symbol, name)] if candidate.casefold() == correct.casefold() else []}

            with patch.object(server, "fetch_search_response", side_effect=provider) as fetch:
                self.assertIn("matchedQuery", server.search_stocks(typo)[0])
                before = fetch.call_count
                exact = server.search_stocks(correct)
                self.assertEqual(fetch.call_count, before)
                self.assertNotIn("matchedQuery", exact[0])

    def test_corrected_alias_keeps_same_company_listings_and_omits_unrelated_hits(self):
        def provider(query, fuzzy, deadline):
            if fuzzy:
                return {"quotes": [stock("GSHD", "Goosehead Insurance, Inc."), stock("GOOS", "Canada Goose Holdings Inc.")]}
            if query == "Google":
                return {"quotes": [stock("GOOG", "Alphabet Inc."), stock("GOOGL", "ALPHABET INC."),
                                   stock("UNRELATED", "Other company")]}
            return {"quotes": []}
        with patch.object(server, "fetch_search_response", side_effect=provider):
            results = server.search_stocks("Googel")
        self.assertEqual([result["symbol"] for result in results], ["GOOG", "GOOGL"])
        self.assertTrue(all(result["matchedQuery"] == "Google" for result in results))

    def test_legitimate_exact_and_prefix_queries_do_not_probe_corrections(self):
        for query, symbol, name in [("F", "F", "Ford Motor Company"), ("C", "C", "Citigroup Inc."),
                                    ("AAPL", "AAPL", "Apple Inc."), ("TSLA.TO", "TSLA.TO", "Tesla, Inc."),
                                    ("Mic", "MSFT", "Microsoft Corporation")]:
            with self.subTest(query=query), patch.object(server, "fetch_search_response", return_value={"quotes": [stock(symbol, name)]}) as fetch:
                result = server.search_stocks(query)
                self.assertEqual(result[0]["symbol"], symbol)
                self.assertNotIn("matchedQuery", result[0])
                self.assertEqual(fetch.call_count, 1)

    def test_unknown_company_swap_uses_provider_instead_of_company_aliases(self):
        def provider(query, fuzzy, deadline):
            return {"quotes": [stock("CDRX", "Cedar Technologies")] if query == "Cedar" else []}
        with patch.object(server, "fetch_search_response", side_effect=provider):
            result = server.search_stocks("Cedra")
        self.assertEqual(result, [{"symbol": "CDRX", "name": "Cedar Technologies", "exchange": "Provider exchange", "matchedQuery": "Cedar"}])

    def test_fallback_variants_are_bounded_and_do_not_swap_spaces_or_identical_letters(self):
        self.assertLessEqual(len(swap_queries("abcdefghijklmnopqrstuvwxyzabcdef")), 12)
        self.assertEqual(swap_queries("F"), [])
        self.assertEqual(swap_queries("a" * 33), [])
        self.assertEqual(swap_queries("aaaa"), [])
        self.assertTrue(all(variant[2] == " " for variant in swap_queries("ab cd")))
        calls = []
        def provider(query, fuzzy, deadline):
            calls.append((query, fuzzy))
            return {"quotes": []}
        with patch.object(server, "fetch_search_response", side_effect=provider):
            self.assertEqual(server.search_stocks("abcdefghijklmnopqrstuvwxyzabcdef"), [])
        self.assertEqual(len(calls), 13)

    def test_fallback_failures_keep_real_matches_but_do_not_fake_empty_success(self):
        for has_direct in (True, False):
            with server.SEARCH_LOCK:
                server.SEARCH_CACHE.clear()
            def provider(query, fuzzy, deadline):
                if fuzzy:
                    return {"quotes": [stock("ZZZ", "Unrelated Industries")] if has_direct else []}
                raise server.MarketDataError("Unavailable")
            with patch.object(server, "fetch_search_response", side_effect=provider):
                if has_direct:
                    self.assertEqual(server.search_stocks("Qwerty")[0]["symbol"], "ZZZ")
                else:
                    with self.assertRaises(server.MarketDataError):
                        server.search_stocks("Qwerty")

    def test_primary_failure_remains_an_error_without_probing(self):
        with patch.object(server, "fetch_search_response", side_effect=server.MarketDataError("Unavailable")) as fetch:
            with self.assertRaises(server.MarketDataError):
                server.search_stocks("Nivdia")
            self.assertEqual(fetch.call_count, 1)

    def test_no_new_fallback_batch_starts_after_shared_deadline(self):
        clock = [0]
        def provider(query, fuzzy, deadline):
            self.assertTrue(fuzzy)
            self.assertEqual(deadline, 6)
            clock[0] = 7
            return {"quotes": [stock("ZZZ", "Unrelated Industries")]}
        with patch.object(server.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(server, "fetch_search_response", side_effect=provider) as fetch:
            result = server.search_stocks("Qwerty")
        self.assertEqual(result[0]["symbol"], "ZZZ")
        self.assertEqual(fetch.call_count, 1)


if __name__ == "__main__":
    unittest.main()
