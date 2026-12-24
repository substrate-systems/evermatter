"""Take a marked statement out of the memory (OpenSpec forget-a-statement-everywhere).

``pages`` cuts pages with their kept versions and deletes marked pages whole; ``journal`` cleans the
page journal of a store vault; ``store`` cuts the rows, history and copies of a record collection. No command calls them yet. The words to remove are passed with each
call and live in memory only: nothing here logs, raises, reports or records them.
"""
