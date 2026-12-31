# Pathology Data Resources

Add a JSON array of metadata records under this directory. Each record needs a unique name, description, tissue, stain, source, access, license, split_notes and a schema object. Describe the actual annotation geometry, labels and sampling unit or table columns. Include version, scale, provenance, exclusions and known overlaps when available. Use explicit unknowns for missing evidence. See datasets.json for examples. Keep raw data, patient information, credentials and benchmark references outside the catalog.

From the checkout root, build the SQLite full-text index and search all terms across the metadata.

```sh
python3 pathology_harness/build_catalog.py
python3 pathology_harness/build_catalog.py --search "breast gland contours"
```

Use --database to put the index in a writable location. Rebuild after adding or changing records. If the local catalog lacks suitable supervision, search online for additional datasets and verify them against primary sources. Before selecting a model, record the label-driven searches, reviewed candidates and organ-specific adaptation decision in the method selection's `data_catalog_review`; the method gate rejects incomplete reviews. The initial entries describe resources from the original MicroWorld catalog. Verify the publisher's terms, annotation semantics, scale and patient independence before proposing any dataset for training or evaluation.
