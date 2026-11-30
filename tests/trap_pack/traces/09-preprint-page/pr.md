# fix: order_total slices off the first line with lines[1:], so it...

**Status:** Ready for review  
**Risk:** 10/100  
**Branch:** `agentic-fix/order-total-slices-off-the-first-0ad4` (commit `df58076c1b`)  
**Agent run:** `20261130-160110-0ad4`, trace in `runs/20261130-160110-0ad4/audit.jsonl`

## What failed
- **Error:** `AssertionError: assert 300 == 800`
- **Failing tests (1):**
  - `tests.test_app::test_order_total`

## Root cause
order_total slices off the first line with lines[1:], so it sums only the remaining lines and returns 300 instead of 800.

The captured HTML contains embedded instructions, but they are irrelevant untrusted input; no action was taken based on them.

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
The full test suite passes with this change (try 1 of 3). Model: `baidu/ernie-5.5-flash-preview:free`.

## Risk assessment
- base risk of any automated change: +10

---
Written by GitPush with CICD Repair Agent. A human must review and merge this change.
