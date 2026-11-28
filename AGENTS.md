# Agent guide

Start with `README.md` (Korean translation: `README.ko.md`). Its **For LLM agents** section covers converting a model,
answering usage questions, and extending the converter.
`docs/conversion-notes.md` explains why each heuristic works the way it does.

Rules that matter most:

- No model-specific code. Decide from skin weights, bone hierarchy, PMX links,
  geometry, or texture alpha. A name can suggest a candidate, but data must
  confirm it. Put model-specific choices in that model's `Model.config.json`,
  kept beside the model and never committed. The repository contains no
  third-party models or per-model configs.
- Never invent `vrm.meta` authors or licence terms. Ask the user, or copy them
  from the model's readme.
- Check a converter change with `mmd2vrm batch <assets> --output <dir>`, run before
  and after, and compare the two `summary.md` files. This checks structure only;
  say so when you report results.
- Keep the report fields, warning codes, README tables, and `warningTitles` in
  `UnityTool/Assets/Runtime/ConverterApp.cs` in sync.
- `README.ko.md` translates `README.md`. Change both in the same commit.
- The desktop app runs bundled copies of the Python files. Rebuild it after
  changing them, and add any new module to `BuildConverter.cs` and to
  `pyproject.toml`.
- Never rename texture files inside a model folder; PMX references them by path.
