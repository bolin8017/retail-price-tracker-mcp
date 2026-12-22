# Changelog

## Unreleased

### Fixes

- UNIQLO checks follow the tracked style when its listing is split up or
  retired. A successor listing that only mentions the style code in its title no
  longer wins over the style's own (often clearance) listings.
- UNIQLO checks report the cheapest in-stock listing of the tracked style, so a
  clearance listing for some colors is noticed while the original listing still
  sells at full price. The suffix in a `/products/E486091-000` URL no longer
  selects a listing; a `productCode=u...` URL still does.
- The `url` in a UNIQLO check result opens the listing the price came from,
  instead of the stored `/products/` URL, which the site answers with a 404.

## 0.2.0 - 2026-12-05

### Breaking

- Requires the MCP Python SDK 2.x (`mcp>=2.0,<3`). The server was written
  against 1.x, and since `pyproject.toml` allowed any `mcp>=1.0`, a fresh
  `uvx` install resolved mcp 2.x and failed at import. Tools, their schemas and
  results are unchanged, and the server still negotiates older protocol
  versions with existing clients.

### Fixes

- Expected tool failures (unknown product id or URL, missing image, OCR extra
  not installed) still reach the model as their message; under mcp 2.x they
  would otherwise be reduced to a bare "Error executing tool". The CLI and the
  server now share one definition of which failures are expected.
- UNIQLO checks never guess anymore: a search with no confident match returns
  `unsupported_live_fetch` instead of recording another product's price, and
  malformed API responses (non-JSON, unexpected shape) take the same safe path.
- Re-adding a tracked URL preserves the stored target price, sale opt-out, and
  sizes; omitted fields keep their values instead of resetting to defaults.
- Failed checks are recorded as "no observation": they no longer erase the
  stored price baseline, fabricate fresh-looking history datapoints from stale
  prices, or mask restock detection. A missing UNIQLO `stock` field counts as
  no observation too (confirmed against a live API capture).
- `sale_label` events are edge-triggered too: they fire when a sale label
  appears or changes, not on every check while the sale lasts, so a cron job
  that reports events no longer repeats the same sale every day. A failed
  check in between does not count as the sale ending.
- `below_target` and out-of-stock events are edge-triggered — they fire when
  the state is entered, not on every check while it persists, so cron
  summaries stay silent when nothing changed.
- `price_history` honors the full `days` window instead of silently capping at
  the 200 most recent rows.
- OCR resolution: price hints prefer currency-anchored numbers over sizes and
  measurements, and short product-name lines with CJK punctuation are kept.
- CLI: new `check-all`, `history`, and `remove` subcommands; expected errors
  print concise messages instead of tracebacks.
- Opening a database that does not exist yet from several processes or
  threads at once no longer fails with "database is locked": the file is
  built under a temporary name and published atomically, already in WAL mode.
- SQLite hygiene: foreign keys enforced, connections closed deterministically,
  `updated_at` uses the wall clock, and event rows describe their own
  transition instead of always storing prices.

### Supported platforms, CI and docs

- Python 3.13 and 3.14 are supported and tested.
- CI also tests the declared dependency range, not only the lockfile: the
  newest releases (what a fresh `uvx` install gets) and the declared floors,
  weekly as well as on every push, so an upstream break shows up without one.
- The skill's install-verification command now actually prints help,
  `uv sync --extra dev` is the canonical dev setup matching CI's lockfile, the
  OCR extra is documented for both a local clone and `uvx`, and CI measures
  coverage.

## 0.1.0 - 2026-07-23

- Initial MCP server scaffold.
- SQLite product and price-history storage.
- Adapter architecture with generic static and UNIQLO Taiwan placeholder adapters.
- Hermes skill and documentation.
- UNIQLO Taiwan search-based price fetcher for current min price, origin price,
  sale hints, and stock flag.
- `resolve_product` MCP tool and CLI command for candidate lookup from names,
  OCR text, or product codes.
- `resolve_product_from_image` MCP tool and `resolve-image` CLI command that run
  optional OCR on a local image, derive a search query from the extracted text,
  and resolve product candidates. OCR is an optional `ocr` extra (PaddleOCR);
  the core install stays lightweight and tests use a static OCR provider.
- `restock` event when a tracked product transitions from out-of-stock to
  in-stock between checks, so cron summaries can report restocks as documented.
- `notify_on_sale` now actually suppresses `sale_label` events when disabled.
- Shared `is_in_stock` stock-flag helper used by the UNIQLO adapter and restock
  detection.
- SQLite connections now use WAL journaling and a busy timeout so the MCP
  server and a cron job can read/write concurrently without lock errors.
- `py.typed` marker so downstream consumers get the package's type hints.
- Install docs now run the server via `uvx --from git+https://...` (or a local
  clone) because the package is not published to PyPI; the previous
  `uvx retail-price-tracker-mcp` examples did not resolve.
- OCR now actually runs: the `ocr` extra also installs the `paddlepaddle`
  runtime, and the PaddleOCR provider was updated to the 3.x API (`predict()` +
  `rec_texts`) with oneDNN disabled to avoid a PP-OCRv6 inference crash on some
  CPUs.
- Fix the resolve → track → check chain. `resolve_product` now builds UNIQLO
  URLs from the searchable style code (`products/E<code>-000`) instead of the
  internal `productCode`, so a product found by name/photo can actually be
  price-checked. OCR query building also drops marketing/disclaimer sentences,
  so a real in-store product-sign photo resolves to candidates instead of none.
