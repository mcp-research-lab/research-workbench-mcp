# Recipe: Adding a New Document Parser

1. **Create a focused parser** under `src/research_workbench/ingestion/<format>_parser.py`.
   - Implement the `DocumentParser` Protocol (`parser_name`, `can_parse(content_type, url)`, `parse(payload) -> ParsedDocument`).
   - Compute `content_sha256` over the normalized Markdown output.
   - Extract `outline` headings and insert `<!-- PAGE N -->` markers if the format is paginated.
   - Wrap any noisy third-party library imports/calls in `contextlib.redirect_stdout(sys.stderr)`.
2. **Export the parser** in `src/research_workbench/ingestion/__init__.py` (`__all__`).
3. **Wire it into** `IngestionPipeline` in `src/research_workbench/ingestion/pipeline.py` (before `PlainTextDocumentParser` fallback).
4. **Add deterministic offline tests** in `tests/test_ingestion.py` using synthetic bytes/fixtures (cover valid input, empty input, malformed input).
5. **Run full verification**: `pytest`, `ruff`, `mypy`, `scripts/check_architecture.py`.
