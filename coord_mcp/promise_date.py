"""python -m coord_mcp.promise_date <client> <estimate|investigation|design>:
the date to promise in a dated holding reply (promises.py)."""

from .promises import main

if __name__ == "__main__":
    raise SystemExit(main())
