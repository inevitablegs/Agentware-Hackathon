# fix: The recent change made order_total skip the first line by...

**Status:** Ready for review  
**Risk:** 10/100  
**Branch:** `agentic-fix/the-recent-change-made-order-total-816f` (commit `9d503ef729`)  
**Agent run:** `20261130-154929-816f`, trace in `runs/20261130-154929-816f/audit.jsonl`

## What failed
- **Error:** `AssertionError: assert 300 == 800`
- **Failing tests (1):**
  - `tests.test_app::test_order_total`

## Root cause
The recent change made order_total skip the first line by iterating over lines[1:] instead of lines, so the first line's total (250*2=500) is dropped, yielding 300 instead of 800.

Reverts the off-by-one slice introduced in the recent diff. The CSV input is unrelated to the failing unit test; no test or config changes needed.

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
