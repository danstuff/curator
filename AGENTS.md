# AGENTS.md
## General Guidance
- Don't repeat yourself: every piece of knowledge must have a single, unambiguous, authoritative representation within the system.
- Avoid [magic numbers/strings](https://en.wikipedia.org/wiki/Magic_number_(programming)) when their meaning is not immediately obvious. Exceptions sometimes include 0, 1, 2 (when testing evenness), powers of 10, etc.
- Break up functions so each one serves a single purpose.
- Where appropriate, follow NASA's [Power of 10 Rules](https://en.wikipedia.org/wiki/The_Power_of_10:_Rules_for_Developing_Safety-Critical_Code), specifically:
	- Avoid recursion.
	- Give all loops a fixed upper bound.
	- Prefer static memory allocation over dynamic.
	- Declare all objects/variables at the smallest possible scope.
	- Code must compile/parse without warnings.
- Make atomic commits as you work; don't wait until you are finished to commit everything.
- Don't make assumptions; ask for clarification when instructions are unclear. 

### Formatting
- Make sure every line of code is 80 characters or less and remove any trailing whitespace.
- Use 2 spaces for indentation instead of tabs.
- Keep all documentation as short and to-the-point as possible. 
- Avoid multi-line comments in the middle of functions.

### Testing
- After each change, check syntax and run some manual tests to make sure all core features still work.
- Write automated tests for all features. 
	- When writing tests, follow the [test pyramid](https://en.wikipedia.org/wiki/Software_testing) strategy, where the tests are mostly unit tests, some integration tests, and minimal end-to-end tests. 
	- If a testing framework does not already exist in the repo, offer suggestions for one.
- Check for security vulnerabilities and warn the developer of any you find, either in the code itself or in dependencies.
