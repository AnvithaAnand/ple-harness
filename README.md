# Engineering task harness

This candidate uses Pi and the official PLE task protocol. The declared target is `google-cloud/claude-opus-5-5`. The evaluator provides its own credentials for hosted evaluation. Local model access is separate.

## Workflow

The server exposes task tools over a relay. For assignments with a declared archive and a task.md ancestor, it resolves the task directory inside the task environment. It matches named spreadsheet deliverables to unambiguous .xlsx templates under templates/ or project/templates/. The agent receives working copies under .ple-work/ and relative paths. The template files remain unchanged.

The validator reopens archive members. If an invalid workbook has a populated working copy with the required sheets and headers, the harness can restore that copy while preserving the earlier raw archive outside the requested output directory. It does not infer table mappings from tab position. Ambiguous templates and absent evidence need further work.

A bounded repair pass runs scripts inside the task container and rechecks the resulting ZIP. The repair runner reads the best accepted checkpoint and commits one improved member at a time. Validation can detect structural and some source or numerical errors. It cannot certify engineering correctness.

## Verification

Run `python -B -m unittest discover -s tests -v` from this repository with the Python dependencies installed. The spreadsheet integration test also requires openpyxl and PyMuPDF in the task environment. It skips on a minimal harness-only installation.

Use the current [Google PLE kit](https://github.com/google-research/ple) for a build, artifact review and full check. A full check can make model requests. Store any local configuration outside the repository. Do not commit credentials or mount prior outputs into an agent workspace.

Only the official eval/run.py exporter should populate artifacts/. Generate fresh exports for the intended revision and commit them before final checks. There are no inherited outputs in the candidate tree. An empty artifact review or a successful build alone does not demonstrate submission readiness.
