# Pathology Data Resources

Add a JSON array of metadata records under this directory. Each record needs a unique name, description, tissue, stain, source, access, license, split_notes and a schema object. Describe the actual annotation geometry, labels and sampling unit or table columns. Include version, scale, provenance, exclusions and known overlaps when available. Use explicit unknowns for missing evidence. See datasets.json for examples. Keep raw data, patient information, credentials and benchmark references outside the catalog.

From the checkout root, build the SQLite full-text index and search all terms across the metadata.

```sh
python3 pathology_harness/build_catalog.py
python3 pathology_harness/build_catalog.py --search "breast gland contours"
```

Use --database to put the index in a writable location. Rebuild after adding or changing records. If the local catalog lacks suitable supervision, search online for additional datasets and verify them against primary sources. Before selecting a model, record the label-driven searches, reviewed candidates and organ-specific adaptation decision in the method selection's `data_catalog_review`; the method gate rejects incomplete reviews. The initial entries describe resources from the original MicroWorld catalog. Verify the publisher's terms, annotation semantics, scale and patient independence before proposing any dataset for training or evaluation.

## Checking and downloading pinned datasets

Do not treat a dataset as unavailable just because one local directory lacks it. Entries with an `acquisition` object record a primary-source recipe (currently a pinned `github-tree` commit with explicit repository paths). Check an existing dataset copy, or fetch and hash-verify missing files, using the same CLI:

```sh
python3 pathology_harness/build_catalog.py --check --dataset "DATASET NAME" --data-root /path/to/dataset_root --receipt /path/to/acquisition_report.json
python3 pathology_harness/build_catalog.py --fetch --dataset "DATASET NAME" --data-root /path/to/dataset_root --receipt /path/to/acquisition_report.json
```

For a `github-tree` entry, files are placed under `data_root/<destination>/<repository path>` and checked against the Git blob SHA-1 and exact byte size from the pinned commit. `--fetch` downloads only missing or mismatched files and never silently ignores a hash mismatch. An entry can pin a hash-verified `manifest` under `data_catalog/` so checks do not repeatedly depend on the full recursive GitHub tree API; without a manifest, the tool queries that API at the pinned commit. Record the verification report with the run's dataset provenance. If an entry has no acquisition recipe, either add one from primary publisher documentation (with a pinned version/commit and hashes) or record the access attempt and limitation before declaring the dataset unavailable.
