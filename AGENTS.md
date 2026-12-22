# Architecture review

- Each round, compare the proposed change with docs/ARCHITECTURE.md. Identify
  the component that owns the behavior and reuse the existing implementation.
- Check the evidence gate, default behavior, and data boundaries. Report any
  drift, what the tests show, and whether the next step should change.

# Release policy

- Keep ordinary commits and CI runs unreleased. Record changes under Unreleased.
- Wait for explicit approval from the repository owner for each release before
  bumping the version, creating a tag, publishing, or retrying publication.
- For an approved release, advance only the patch number by one, update
  pyproject.toml and CHANGELOG.md, and wait for the exact main commit to pass CI.
- Run release.yml manually on main with the approved version. Verify that PyPI
  and GitHub Releases contain the same wheel and source archive.
- `--base-ref` and `--ir-cache` are opt-in features. Do not make them the
  default until the published performance budget and dependency-closure
  behavior have been reviewed.
