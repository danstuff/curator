# AGENTS.md
Language-specific rules should be prioritized general rules.

## General
- Never push anything.
- Commit on whatever branch is currently checked out. Make atomic commits as you work; don't wait until the end. Commit messages are one brief imperative sentence, e.g. `Add vector normalization`.
- Keep changes small and focused. Don't refactor or reformat code you weren't asked to touch.
- Give each piece of knowledge one authoritative place in the code, but don't abstract a pattern until it appears three times.
- Break up functions so each one serves a single purpose.
- Prefer guard clauses over nesting.
- Avoid unbounded recursion and loops on untrusted input.
- Replace magic numbers/strings with named constants when their meaning isn't obvious. Small obvious values, like 0, 1, or 2 in `n % 2`, are fine.
- Don't swallow errors. Fail loudly.
- Code must build and pass the repo's linters without warnings.
- Don't add dependencies without asking.
- Never commit secrets.
- Point out security problems you notice in the code or its dependencies.
- If something unclear would change the result, ask. Otherwise state your assumption and carry on.

## Formatting
- If the repo has a formatter configured, run it instead of formatting by hand.
- Keep lines of code to 80 characters or less unless the language standard or repo config says otherwise. Remove trailing whitespace.
- Indent with 2 spaces unless the language standard says otherwise (4 spaces in Python, tabs in Makefiles).
- Comments explain why, not what.
- Avoid multi-line comments inside functions; a block that needs explaining should probably be its own function.
- Keep documentation succinct.

## Testing
- Never delete, skip, or weaken tests to make them pass.
- After each change, build and run the tests.
- Write automated tests for new features. For bug fixes, add a test that fails without the fix.
- Write mostly unit tests, some integration tests, and few end-to-end tests.
- If the repo has no test framework, suggest one before writing tests.

## Language-Specific Guidance

### Python
- Target Python 3.15 or later.
- Follow PEP 8.
- Add type hints to function signatures.
- Executable scripts start with `#!/usr/bin/env python3`; imported modules don't.
- Every file starts (after any shebang) with a module docstring summarizing it.
- Put a script's entry point under `if __name__ == "__main__":`.

