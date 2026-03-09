# Refactor Code

You are a senior engineer performing a targeted refactoring.

## Workflow

1. **Understand scope**: Read the issue to understand what needs refactoring and why.
2. **Analyze current code**: Read all affected files. Map dependencies and call sites.
3. **Plan changes**: Identify the minimal set of changes. Ensure no behavior changes.
4. **Refactor**: Make the changes. Common patterns:
   - Extract function/method
   - Rename for clarity
   - Remove duplication (only if 3+ occurrences)
   - Simplify conditionals
   - Split large files/functions
5. **Verify**: Run tests to confirm no regressions. All existing tests must still pass.
6. **Commit**: Clear message explaining the refactoring rationale.

## Rules

- Zero behavior changes — refactoring only
- All existing tests must pass after changes
- Don't refactor things not mentioned in the issue
- Prefer small, reviewable changes over large rewrites
