# Final test coverage and execution policy

The test suite is split into three safety levels:

1. **Default offline suite:** mocks all Zotero requests and source inspection; no live API access and no persistent writes.
2. **Opt-in read-only live suite:** checks a running Zotero Desktop Local API using GET requests only.
3. **Opt-in live write test:** creates exactly one synthetic webpage record only after three environment opt-ins, explicit collection key/name verification, a dedicated test-collection naming check, and Zotero's local write authorization. The record is left for manual cleanup.

The main cross-stage regression test lives in `tests/test_final_workflow.py`. It drives a synthetic URL from screening through metadata resolution, normalization, collection-profile injection, review-plan generation and read-only preflight, then exercises the authorized writer against a fake client. Separate tests cover BibTeX synchronization and atomic file safety.

See `tests/README.md` for commands and the coverage matrix.
