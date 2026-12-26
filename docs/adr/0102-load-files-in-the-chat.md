# 0102. Load files by asking the assistant

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0016 (landing zone), ADR-0045 (the assistant proposes, people decide), ADR-0100 (documents as rows)

## Context
Loading a file meant knowing the Ingest page and its settings: source, format, table, mode. The assistant could not see which files there are, so
it could only guess the parameters of `ingest_file`.

## Decision
- A read tool `list_files` (engineer) lists the files in the landing zone: path, size, time and format, newest first. It never opens a file.
  Connected apps have it too.
- `propose_load_files` takes a file, a folder or a pattern, and if the person named one, a table. The platform works out the rest: the format,
  a Bronze table named after the files, and whether documents are made searchable. The proposal says how many files go into which table, and
  whether that table is new, gets more rows, or has its rows replaced.
- When the person also wants files that arrive later, it proposes a file trigger (ADR-0031) for that folder and ending as well. A trigger does
  not count the files that are there when it is made, so the run for those is a proposal of its own.
- The proposal is an ordinary run of `ingest_file`. It passes the same checks and starts only when the person starts it.
- Both tools are offered only when the conversation speaks of files, to keep the instructions short for small models.
- Engineers get **Add files** in the chat. It uploads to a new folder under `landing/uploads/`, so that no earlier file is replaced, and
  writes the request into the message box, where it can be changed before it is sent.

## Alternatives
- Let the assistant start the load itself: rejected, it never changes anything (ADR-0045).
- Put the text of a file into the conversation: it does not fit a small model, and the result is not a table others can use.

## Consequences
- Rows of a file that is loaded twice are there twice, as on the Ingest page. The proposal says that rows are added.
- Uploaded files stay in the landing zone until someone removes them.
- **Rollback:** revert the change. A table that was loaded can be dropped, or taken back to an earlier snapshot.
