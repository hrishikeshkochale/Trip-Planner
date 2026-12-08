# Legacy: v1 notebook

`Trip_Planner.ipynb` is the first version of this project: a Colorado group trip
with interest-based ideas and a four-way expense split. Only its printed output
was saved; its code cells are empty, so it cannot be re-run.

What survived into version 3:

* the expense split, now `trip_planner/expenses.py` (integer cents, fair rounding,
  a settle-up plan checked against a brute-force optimum in the tests);
* the original example (H paid 400 for food, S paid 100 for kayaks) is still a test
  case in `tests/test_expenses.py`.

Everything else (flights, hotels, famous places, routes, weather, budget, the app and
the Claude agent) is new in version 3.
