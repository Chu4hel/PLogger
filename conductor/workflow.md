# Project Workflow

## Guiding Principles

1. **The Plan is the Source of Truth:** Track work in the relevant `plan.md`.
2. **The Tech Stack is Deliberate:** Document stack changes in `tech-stack.md` before implementation.
3. **Test-Driven Development:** Write failing tests before changing behavior.
4. **High Code Coverage:** Keep coverage above 80% for `plogger`.
5. **Documentation Matches Behavior:** Update README files, docstrings, and specifications in the same change.
6. **Explicit Authorization for Shared Actions:** Do not commit, publish, push, or create checkpoints unless the user requests it.

## Task Workflow

1. **Select a task** from `plan.md`.
2. **Mark it in progress** by changing `[ ]` to `[~]`.
3. **Write failing tests** for behavior changes and confirm the expected failure.
4. **Implement the minimum change** needed to pass the tests.
5. **Run the full suite** and review edge cases.
6. **Update documentation** affected by the change. Documentation-only tasks do not require artificial test changes.
7. **Verify coverage and links** using the commands below.
8. **Review the diff** for unrelated changes, secrets, and generated files.
9. **Commit only when requested.** If a commit is created, record its real SHA in `plan.md`; never invent SHA or checkpoint markers.

## Phase Verification Protocol

When a phase is complete:

1. Announce and run the automated test and coverage commands.
2. If tests fail, fix the underlying issue before marking work complete.
3. Provide concrete manual verification steps with commands and expected results.
4. Await explicit user confirmation before marking a `Conductor - User Manual Verification` task complete or closing its track.
5. Create checkpoint commits or Git notes only when explicitly requested.

## Development Commands

### Setup

```bash
poetry install
```

### Tests

```bash
poetry run pytest
```

### Coverage

```bash
poetry run pytest --cov=plogger --cov-report=term-missing
```

### CLI Smoke Test

```bash
poetry run python examples/task_estimator.py --help
```

### Branching

The primary branch is `master`. Create feature branches from `master` unless the user specifies another base.

## Testing Requirements

### Unit Tests

- Cover success, failure, fallback, and boundary cases.
- Use pytest fixtures for temporary files and directories.
- Mock external failures such as disk write errors.
- Rotation tests must exceed `max_entries` and assert the expected remaining rows.

### Integration and E2E Tests

- Verify CSV schema, row order, validation, and rotation behavior.
- Exercise the task-estimator CLI across separate processes.
- Validate JSON output, error codes, and state preservation.

## Code Review Checklist

1. **Functionality**: The implementation matches the specification and handles documented fallbacks.
2. **Code Quality**: Code follows PEP 8, Google-style docstrings, and the project type-hinting rules.
3. **Testing**: Relevant tests pass and coverage remains above 80%.
4. **Documentation**: README files, docstrings, and track documents match the behavior.
5. **Security**: No secrets are committed; file paths and external input are handled safely.
6. **Performance**: CSV reads, writes, and rotation do not perform avoidable work.

## Commit Guidelines

Use Conventional Commits:

```text
<type>(<scope>): <description>
```

Common types: `feat`, `fix`, `docs`, `test`, `refactor`, `chore`.

Examples:

```bash
git commit -m "docs(readme): document ISO 8601 rotation"
git commit -m "test(rotation): verify group timestamp removal"
git commit -m "fix(logger): handle invalid metric values"
```

Commits are created only after explicit user authorization.

## Definition of Done

A task is complete when:

1. The requested change is fully implemented.
2. Behavior changes have passing tests; documentation-only changes have accurate examples and links.
3. Coverage meets the project threshold when code behavior changes.
4. Public APIs and changed behavior are documented.
5. The diff has been reviewed and contains no unrelated generated files or secrets.
6. Required manual verification has been confirmed by the user.
7. `plan.md` reflects the actual state without invented commit or checkpoint markers.

## Emergency Procedures

### Critical Bug

1. Create a branch from `master` when work can proceed safely.
2. Write a regression test that reproduces the bug.
3. Implement the smallest correct fix.
4. Run the full suite and document the result.

### Data Corruption

1. Stop writes to the affected file.
2. Preserve the corrupted file for diagnosis.
3. Restore from a known-good backup if available.
4. Add a regression test before resuming normal operation.

### Security Issue

1. Rotate exposed secrets.
2. Review access and repository history.
3. Patch the vulnerability and add a regression test.
4. Notify affected users when appropriate.

## Release

```bash
poetry build
```

Publishing with `poetry publish` and pushing release commits or tags require explicit user authorization.
