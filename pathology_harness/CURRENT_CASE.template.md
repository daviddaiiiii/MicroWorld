# Current pathology case

- **Run ID:**
- **Run directory:**
- **Case state:** ACTIVE / QUEUED / WAITING_USER / COMPLETE
- **Request and requested scale:**
- **Source workflow:** physical / virtual_slide (resolve before acquisition or tool routing)
- **Specimen metadata (not evidence):** organ/tissue and stain; objective magnification for physical only

## Evidence and acquisition

- **Retained source:** user or agent virtual prompt; human handoff for physical sources
- **Human acquisition review (physical only):** focus/illumination/artifact status; pass/fail and reviewer note
- **Field or ROI coverage review (physical only):** tissue represented, exclusions, pass/fail
- **Mosaic review (physical only):** mosaic ID; tile count; tile/seam/coverage review; rejected areas; pass/fail
- **Virtual source (when applicable):** slide/prompt ID, original and native ROI digests, bounds, MPP provenance, readable pyramid
- **Virtual acquisition QC / autofocus / objective prompt:** not applicable
- **Agent virtual navigation:** retained overview/context prompts, coverage plan and exclusions; distinguish context from model inputs
- **Pixel scale and provenance:** source MPP for virtual; existing objective/scale workflow for physical

## Model route

- **Read:** `pathology_harness/harness.py`, `pathology_harness/model_catalog.md`, and each routed `skills/*/SKILL.md`
- **Requested labels:**
- **Data catalog review (searches, candidates, eligibility, overlap):**
- **Organ-specific adaptation decision and rationale:**
- **Candidate model/head and checkpoint:**
- **Training/validation domain:**
- **Decision:** direct transfer / validated adaptation / available model / blocked
- **Stable task family and related failure IDs reviewed:**
- **Frozen method plan and hash:**
- **Run readiness:**
- **Predeclared criteria, disjoint patients, prior test/GT exposure:**
- **Unsupported requested endpoints and exact missing evidence:**
- **Input preparation:**

## Execution and review

- **Verified runtime:** pending
- **Inference status:** pending
- **Actual output labels:**
- **Prediction/overlay QC:** pending
- **Performance and missing evidence:** pending
- **Acquisition and result provenance verification:** pending

## Handoff

- **Current block or uncertainty:**
- **Recovery attempts and evidence:**
- **Human handoff required before analysis:**
- **Safe independent work completed:**
- **Next improvement:** change, comparison cohort and baseline, success metric, and stopping rule
