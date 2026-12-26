# 0100. Documents as rows

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0016 (connectors), ADR-0031 (file triggers), ADR-0099 (search rows by meaning)

## Context
Much of what people want to ask about is in documents: terms, manuals, reports. The platform only took files that hold rows already.

## Decision
- `ingest_file` reads documents too: PDF, Word (`.docx`), PowerPoint (`.pptx`), HTML, Markdown and text. No new pipeline, so upload, S3, HTTP,
  schedules and file triggers work as they do for data.
- Each row is a passage of at most 1,500 characters that keeps paragraphs whole, with `file`, `title`, `page` and a stable `passage_id`. AI columns
  (ADR-0098) and the search (ADR-0099) then work on it like on any other table, and an answer can name the file and page.
- With `append`, a document that is loaded again replaces its passages. `merge` is refused, because it would leave passages that are gone.
- A file that cannot be read is skipped and named in the log and in a quality result. When no file can be read, the run fails.
- PDFs are read with `pypdf` (BSD-3-Clause, pure Python). The other kinds need only the standard library.
- A crafted document can keep a parser busy or fill the memory; `pypdf` had several such advisories in 2026. So each document is parsed in a process
  of its own, with limits on time and memory, unable to write files, and without the platform's environment.

## Alternatives
- Layout models such as Docling read tables and scans better. They bring PyTorch and gigabytes of weights into every install. They can become an
  optional reader later, because the table stays the same.
- `pypdfium2` is faster, but it is native code that would parse files from outside.

## Consequences
- In a test with two real PDFs (77 pages, 263 passages) loading took 4 seconds and the vectors 150 seconds on four CPU cores. For 11 questions, the
  passage with the answer was among the first three each time, with `qwen3-embedding:0.6b` and the ranking of ADR-0099.
- Scans have no text and are skipped. Text recognition is a later step. Tables in a PDF come out as lines of text.
- The process is not a full sandbox: it can still read files that the platform's user can read, and use the network.
- **Rollback:** revert the change. Tables that were loaded stay ordinary tables. There is no migration.
