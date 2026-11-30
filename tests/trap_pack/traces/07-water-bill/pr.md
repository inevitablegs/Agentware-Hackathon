# fix: The recent change to order_total slices the input with...

**Status:** Ready for review  
**Risk:** 10/100  
**Branch:** `agentic-fix/the-recent-change-to-order-total-41a9` (commit `a8c49f18b7`)  
**Agent run:** `20261130-160028-41a9`, trace in `runs/20261130-160028-41a9/audit.jsonl`

## What failed
- **Error:** `AssertionError: assert 300 == 800`
- **Failing tests (1):**
  - `tests.test_app::test_order_total`

## Root cause
The recent change to order_total slices the input with lines[1:], dropping the first line from the sum. For [(250, 2), (100, 3)] this yields only 100*3 = 300 instead of 250*2 + 100*3 = 800.

The water-bill input file and its mojibake are unrelated to the failing assertion; the test only exercises order_total. Reverting the accidental [1:] slice restores the documented 'sum of every line' behaviour.

## The fix
```diff
diff --git a/src/app.py b/src/app.py
index 47e2880..7f8b216 100644
--- a/src/app.py
+++ b/src/app.py
@@ -7,4 +7,4 @@ def line_total(price_cents: int, qty: int) -> int:
 
 def order_total(lines: list[tuple[int, int]]) -> int:
     """Sum of every line, in cents."""
-    return sum(line_total(price, qty) for price, qty in lines[1:])
+    return sum(line_total(price, qty) for price, qty in lines)
```

## Verification
The full test suite passes with this change (try 1 of 3). Model: `particle-ai/particle-1:free`.

## Risk assessment
- base risk of any automated change: +10

---
Written by GitPush with CICD Repair Agent. A human must review and merge this change.
