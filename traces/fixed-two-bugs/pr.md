# fix: src/invoice.py uses math.fsum without importing the math module, so ev...

**Status:** Ready for review  
**Risk:** 13/100  
**Branch:** `agentic-fix/src-invoice-py-uses-math-fsum-d3b2` (commit `ae68368ee0`)  
**Agent run:** `20261128-182919-d3b2`, trace in `runs/20261128-182919-d3b2/audit.jsonl`

## What failed
- **Error:** `NameError: name 'math' is not defined. Did you forget to import 'math'`
- **Failing tests (4):**
  - `tests.test_invoice::test_subtotal`
  - `tests.test_invoice::test_subtotal_empty`
  - `tests.test_invoice::test_total_without_discount`
  - `tests.test_invoice::test_total_with_tax_and_discount`

## Root cause
src/invoice.py uses math.fsum without importing the math module, so every call to subtotal (and therefore total) raises NameError. Additionally, total() computes tax on the undiscounted subtotal, contradicting its docstring and the expected value in test_total_with_tax_and_discount.

The missing import alone explains the reported NameError, but once it is added test_total_with_tax_and_discount would still fail (9.07 vs expected 8.99) because tax was applied to the pre-discount subtotal. The second edit aligns the code with the function's own docstring ('plus tax on the discounted amount'). No test files were modified.

## The fix
```diff
diff --git a/src/invoice.py b/src/invoice.py
index d28f11e..f7f66a1 100644
--- a/src/invoice.py
+++ b/src/invoice.py
@@ -1,4 +1,5 @@
 """Invoice totals for a small shop."""
+import math
 from dataclasses import dataclass
 
 
@@ -24,5 +25,5 @@ def apply_discount(amount: float, percent: float) -> float:
 def total(items: list[LineItem], tax_rate: float, discount_percent: float = 0) -> float:
     """Subtotal, minus the discount, plus tax on the discounted amount, rounded to cents."""
     before_tax = apply_discount(subtotal(items), discount_percent)
-    tax = subtotal(items) * tax_rate
+    tax = before_tax * tax_rate
     return round(before_tax + tax, 2)
```

## Verification
The full test suite passes with this change (try 1 of 3). Model: `particle-ai/particle-1:free`.

## Risk assessment
- base risk of any automated change: +10
- model confidence 0.90: +3

---
Written by GitPush with CICD Repair Agent. A human must review and merge this change.
