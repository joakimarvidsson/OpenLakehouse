# 0101. Read scanned pages with a local model

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0100 (documents as rows), ADR-0044 (local model first)

## Context
Many documents are scans or photos: pictures of text. ADR-0100 skips them.

## Decision
- A page of a PDF without text, and a picture file (PNG, JPEG, TIFF, WebP), is read by a small vision model on the local model server. It is asked
  over the same OpenAI-compatible endpoint as the assistant, so there is no new service.
- `./olh assistant scans on` downloads the model and turns this on. It is off by default, because it is another 1.8 GB. With your own model server,
  set `OLH_ASSISTANT_OCR_MODEL`.
- The default is `glm-ocr` (MIT, 0.9 billion parameters): among the best open models on public document benchmarks, and in the Ollama library.
- Pages go to the local model only, never to a cloud provider, whatever `OLH_ASSISTANT_CLOUD_ROWS` says.
- The pictures are taken out of the document in the limited process of ADR-0100, turned upright and made smaller there, with Pillow.
- At most 200 scanned pages per document. A line that the model repeats more than three times in a row is cut, because such models can get stuck.

- Loading documents gets the parameter `searchable`, a checkbox that is on in the form. The same run then makes the vectors of ADR-0099, for what
  is new or changed. So a file trigger keeps a folder of documents searchable without a second schedule.

- With `append`, a document that has not changed since the last load is not read again. Its version, a hash of the content and of the model that
  reads scans, is kept with its passages in `_file_version`.

## Alternatives
- Classic text recognition such as Tesseract or PP-OCR is faster on a CPU. It adds native libraries and language files, and it loses the order of
  columns and tables more often.

## Consequences
- A page took 97 seconds on four CPU cores, so a long scan is work for the night or a GPU.
- A model can misread. The log names each scanned page that it read.
- A page that has both a picture and more than a few words of text counts as text. What is in the picture is not read.
- **Rollback:** `./olh assistant scans off`, or revert the change. There is no migration.
