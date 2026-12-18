# Regression checks

Run these commands from the `filler` directory after installing the dependencies.

```powershell
python -B -m unittest discover -s tests
node --test tests/inferences.test.js
node --check public/app.js
```

`test_form_fields.py` covers field formatting and document structure for Forms 1,
2, 3, 5 and 18, signature handling, dates, country codes and shared firm rosters.
`test_uploads.py` covers extraction and uploaded specification handling.
`inferences.test.js` covers review suggestions and applicant/inventor comparisons.
These tests use fixtures and mocked services. They require no cloud credentials.
They include replays of agent-as-applicant errors, the compact PCT request
number, a cloud call exhausting its budget, a title left untranslated and a
failed translation. A failed English rendering must not reach generated forms.

Compact numbers are normalized only in the labelled international-application
field of a recognized PCT request with a matching receiving-office code. The
original compact value is retained as review metadata.

## Private benchmark samples

```powershell
python -B tests/run_benchmark.py --samples "../benchmark forms/sample1" --output "../Benchmark regression output"
```

This uses local OCR for RO/101, creates Word documents with a clearly labelled
sample signature, and checks key fields and specification formatting. It keeps
the request and the unrelated specification in separate outputs. Use the matching
request and specification for a single-application review.

The benchmark files and generated documents remain outside the repository.
The script saves a JSON result alongside the Word documents. It does not access
Ollama, Supabase or PatentScope and does not change the firm profile.

Open the generated documents in Microsoft Word to check page breaks, table
alignment and signature placement. Automated XML checks do not replace this
visual check. The production login and Supabase migration checks performed in
the browser are separate manual integration checks.

Timeout regressions advance a fake clock through slow OCR across multiple PDFs,
responses taking more than 12 seconds, an OCR budget overrun and a reserved
translation phase. They assert that cloud time begins after all local preparation.
Live production tests remain separate and must show actual model responses.

Formatting regressions also check uppercase invention titles and Form 1 agent
names, automatic saved signatures with an explicit opt-out, generation without
a saved signature, Form 5 address continuation alignment, and source section
breaks on the last claim or either side of the abstract title. The latter must
leave the signing block directly after the claims and the title below ABSTRACT.

Publication tests cover explicit Published / Not published / Not confirmed
selections, missing details and dash placeholders, review warnings, conflicting
selections and publication records, and the independent priority filing row.
Unconfirmed PCT status must never silently become Application Filed in Form 3.
