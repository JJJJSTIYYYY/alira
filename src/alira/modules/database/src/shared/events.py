"""Database requests published in the caller's module namespace.

``store.query`` carries ReqRespDTO with ``action`` and ``payload`` in request.
DatabaseHost returns the StoreManager result envelope unchanged in result.
Callers await foreground completion and use get_result to propagate event
errors and cancellation, then inspect the returned business code.
"""

DATABASE_QUERY = "store.query"
