# Engineering task harness

This candidate uses Pi and the official PLE task protocol. The declared target is `google-cloud/gpt-oss-120b`. The evaluator provides its own credentials for hosted evaluation. Local model access is separate.

## Workflow

The server exposes task tools over a relay. For assignments with a declared archive and a task.md ancestor, it resolves the task directory inside the task environment. It matches named spreadsheet deliverables to unambiguous .xlsx templates under templates/ or project/templates/. The agent receives working copies under .ple-work/ and relative paths. The template files remain unchanged.

The validator reopens archive members. If an invalid workbook has a populated working copy with the required sheets and headers, the harness can restore that copy while preserving the earlier raw archive outside the requested output directory. It does not infer table mappings from tab position. Ambiguous templates and absent evidence need further work.

A bounded repair pass runs scripts inside the task container and rechecks the resulting ZIP. The repair runner reads the best accepted checkpoint and commits one improved member at a time. Validation can detect structural and some source or numerical errors. It cannot certify engineering correctness.

## Verification

Run `python -B -m unittest discover -s tests -v` from this repository with the Python dependencies installed. The spreadsheet integration test also requires openpyxl and PyMuPDF in the task environment. It skips on a minimal harness-only installation.

Use the current [Google PLE kit](https://github.com/google-research/ple) for a build, artifact review and full check. A full check can make model requests. Store any local configuration outside the repository. Do not commit credentials or mount prior outputs into an agent workspace.

Only the official eval/run.py exporter should populate artifacts/. Generate fresh exports for the intended revision and commit them before final checks. There are no inherited outputs in the candidate tree. An empty artifact review or a successful build alone does not demonstrate submission readiness.

## Bounded GPT-OSS requests

The Chat Completions hook counts the outgoing messages and tool schemas using
o200k_base. It limits returned text, shortens older results first, and omits
prior reasoning and large saved code bodies from outgoing history. The agent's
session and files remain intact. Tool result IDs, assignment text and file
arguments remain available. If the mandatory history cannot fit, the turn
stops. The limit is 8,000 tokens including the requested completion and a
320-token allowance. Provider tokenization can differ. Pi auto-retries are
disabled on this route. Run the context tests with
`node --test tests/context-budget.test.cjs` after `npm ci`.

## IFC completion review

When the brief names an IFC target and supplied specifications, the harness
reads the original contract and program before the agent starts. It checks the
saved STEP file in a separate process using IfcOpenShell. Checks cover document
structure, aggregation, shape tessellation, footprint, storeys, declared floor
area and the property and graph schema recognized in the supplied documents.
The review does not certify layout feasibility or compliance with all prose
constraints. Explicit successful file reads are tracked separately from shell
commands that mention a file and from validator reads. A read can cover only
part of a document.

The IFC draft starts as a separate working copy. Writing or editing
build_model.py executes that file inside the task container. The harness
reopens the candidate after tool actions, compares structural evidence and
protects the best bytes in the evaluator session. The repair budget is shared
by at most two slices totalling 16 tool actions and 1,100 seconds. A change
in source-read coverage alone cannot promote a file. A saved partial design
can still have unresolved requirements. In archive tasks, build_submission.py
runs in the assignment directory and writes .repair-candidate.zip for review.
Logs record the before and after issues and a digest of the checked file.

### GPT-OSS tool recovery

The extension derives the exact function names from each outgoing tool schema.
An undeclared tool name or the specific pre-dispatch rejection for a write missing both required strings may trigger one corrected model turn within the same context and response budgets. The draft and repair
share a per-task retry marker. Error text never supplies tool arguments.
Only a fresh, valid model tool call can trigger execution. The normal tool
dispatcher still rejects unknown names.

## Calculation checks for archives

For compatible schedules, the model selects a source workbook, worksheet,
detail range, group column and value, applicability statement, operation,
units and destination. The task process ignores model-proposed answers. It
reopens the source, checks the selection against the entire group, rejects
nonliteral values and rows marked reserved or excluded, checks dimensional
compatibility and computes a sum, mean, minimum or maximum using decimal
arithmetic. Only contiguous detail groups and supported units are accepted.

The writer preserves the current archive, adds a source trace in the destination
cell comment and reads the candidate ZIP back. It checks the saved number,
row identity, unit header and scope before atomically publishing a partial ZIP.
The existing repair selector protects verified claims and prior numerical rows.
Declared worksheet tables can supply a schema when no template was issued.

The preview is bounded and may omit relevant sources. Group membership and
arithmetic do not establish that the selected scope governs a design. Review
unresolved requirements separately. Task-specific fixtures stay outside Git.

The write correction reads the field types from the actual outbound schema.
Only the exact missing-pair validation failure qualifies. A partial call, a
dispatched action or a second rejection cannot trigger this recovery. The
model must supply a new call. Error messages never supply filenames or data.
