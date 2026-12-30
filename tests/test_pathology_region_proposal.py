"""Exercise the region proposal workflow with synthetic scores and captures."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pathology_harness" / "scripts"))
import pathology_method_gate as gate
import pathology_region_proposal as region
from pathology_setup import task_intake
from test_pathology_method_gate import evidence, fixture, route_fixture, trial_fixture


class RegionProposalFixture(unittest.TestCase):
    survey_mpp = None
    score_method = None
    legacy_heatmap = True

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.registry = self.root / "history.jsonl"
        self.registry.touch()
        plan, _ = fixture(self.root, self.registry)
        (self.root / "method_plan.frozen.json").unlink()
        query = ("Return a WSI heatmap in Model-Only and Full Harness" if self.legacy_heatmap
                 else "Return a WSI mask overlay in Model-Only and Full Harness")
        self.request = dict(schema_version=1, query=query, source_kind="virtual_slide",
                            source_digest=plan["source_digest"], task_type="assessment",
                            workflow="model_only", required_labels=["normal"])
        plan.update(query=query, purpose="baseline",
                    task_intake=evidence(self.root, "task_request.json", self.request),
                    inference_adapter=evidence(self.root, "adapter.py", "synthetic fixture"))
        self.raster = dict(bounds_level0=[0, 0, 240, 144], size=[30, 18], mpp=[40, 40],
                           review_mpp=[20, 20], review_image_route="Open aligned capture PNGs")
        if self.survey_mpp is not None:
            self.raster["survey_mpp"] = self.survey_mpp
        if self.score_method == "model_score":
            self.raster.update(score_method=self.score_method, cutoff=.5, review_cutoff=.3)
        self.plan = {**plan, "region_proposal": self.raster}
        route_fixture(self.root, self.plan)
        evidence(self.root, "plan.json", self.plan)
        self.frozen = gate.freeze(self.root, self.root / "plan.json", self.registry)
        if self.legacy_heatmap:
            # Simulate a bundle frozen before the visualization field existed.
            del self.frozen["plan"]["region_proposal"]["visualization"]
            self.frozen["plan_sha256"] = gate.digest(self.frozen["plan"])
            evidence(self.root, "method_plan.frozen.json", self.frozen)
        self.build_artifacts()

    def ref(self, name):
        return {"path": name, "sha256": gate.filehash(self.root / name)}

    def build_artifacts(self):
        y, x = np.indices((18, 30))
        original = -(x - 6.) ** 2 - (y - 5.) ** 2
        shifted = -(x - 8.) ** 2 - (y - 7.) ** 2
        va = np.ones_like(x, dtype=bool)
        vb = va.copy()
        vb[-1, :4] = False
        if self.score_method == "model_score":
            original, shifted = np.exp(original / 100), np.exp(shifted / 100)
            self.support, self.blend, self.scores, self.mask, self.recovery = region.model_scores(
                original, shifted, va, vb, self.raster["cutoff"], self.raster["review_cutoff"])
        else:
            self.support, self.blend, self.scores, self.mask, self.recovery = region.proposal_scores(
                original, shifted, va, vb, self.raster["mpp"])
        (self.root / "out").mkdir()
        np.savez(self.root / "out/grids.npz", original=original, shifted=shifted,
                 original_executed=va, shifted_executed=vb)
        Image.new("RGB", self.raster["size"], (125, 112, 105)).save(self.root / "unmarked.jpg")
        with Image.open(self.root / "unmarked.jpg") as image:
            self.base = np.asarray(image.convert("RGB"))
        result = evidence(self.root, "out/result.json", {"completed": True})
        grids = self.ref("out/grids.npz")
        memory = self.review_memory()
        worker = evidence(self.root, "out/memory_worker.json", dict(
            **trial_fixture(),
            source_digest=self.plan["source_digest"],
            method_gate={"plan_sha256": self.frozen["plan_sha256"]},
            adapter_sha256=self.plan["inference_adapter"]["sha256"],
            inference_model_sha256=self.plan["inference_model"]["sha256"],
            input_receipt=memory, memory_receipt_sha256=memory["sha256"],
            output_files={"result.json": result["sha256"], "grids.npz": grids["sha256"]}))
        np.savez(self.root / "plain.npz", blend=self.blend, scores=self.scores)
        self.plain = dict(schema_version=1, plan_sha256=self.frozen["plan_sha256"],
                          result=result, worker=worker, grids=grids, layers=self.ref("plain.npz"),
                          unmarked=self.ref("unmarked.jpg"), **self.images("plain", self.scores, self.support, self.mask))
        self.baseline = evidence(self.root, region.PLAIN_RECORD, self.plain)
        self.field = dict(core_px=[0, 0, 30, 18], context_px=[0, 0, 30, 18], mpp=[20, 20],
                          image=self.ref("view.png"), memory=memory, decision="keep",
                          observation="Synthetic fixture confirms the original boundary.")

    def review_memory(self):
        size, bounds = [60, 36], [0, 0, 240, 144]
        for name in ("capture.png", "view.png"):
            Image.new("RGB", size, (115, 110, 90)).save(self.root / name)
        identity = dict(slide_sha256=self.plan["source_digest"], session_id="synthetic", source_mpp=[5, 5])
        view = self.ref("view.png")
        capture = dict(**identity, id="c1", bounds_level0=bounds, output_size=size, effective_mpp=[20, 20],
                       objective=5, profile_id="virtual-camera-v1", image_file="capture.png",
                       image_sha256=self.ref("capture.png")["sha256"])
        return evidence(self.root, "memory.json", dict(
            **identity, bounds_level0=bounds, output_size=size, output_mpp=[20, 20],
            input_file=view["path"], input_sha256=view["sha256"], captures=[capture]))

    def images(self, name, scores, visible, mask):
        if self.legacy_heatmap:
            kind = "heatmap"
            rendering = region.render_heatmap(self.base, scores, visible)
        else:
            kind = "overlay"
            rendering = region.render_mask_overlay(self.base, mask)
        Image.fromarray(rendering).save(self.root / f"{name}-{kind}.png")
        Image.fromarray(mask.astype(np.uint8) * 255).save(self.root / f"{name}-mask.png")
        return {kind: self.ref(f"{name}-{kind}.png"), "mask": self.ref(f"{name}-mask.png")}

    def write_full(self, fields, excluded=None, added=None):
        if excluded is None:
            excluded = np.zeros_like(self.mask)
        if added is None:
            added = np.zeros_like(self.mask)
        scores = np.where(added, self.blend, self.scores)
        np.savez(self.root / "full.npz", scores=scores, excluded=excluded, added=added)
        record = dict(schema_version=1, baseline=self.baseline, fields=fields, layers=self.ref("full.npz"),
                      **self.images("full", scores, self.support & ~excluded, (self.mask & ~excluded) | added))
        evidence(self.root, region.FULL_RECORD, record)
        return record

    def cli(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            status = gate.main(["verify-region-proposal", "--run-dir", str(self.root),
                                "--registry", str(self.registry), *args])
        return status, json.loads(output.getvalue())


class RegionProposalTests(RegionProposalFixture):
    def test_paired_intake_requires_full_review_when_starting_with_model_only(self):
        self.assertTrue(task_intake(self.request)["region_proposal_full_review_required"])
        for query, workflow, needs_review in (
            ("Return a heatmap", "model_only", False),
            ("Return a heatmap", "plain_harness", False),
            ("Plain Harness heatmap only", None, False),
            ("Model-Only heatmap", None, False),
            ("MO heatmap", None, False),
            ("Heatmap for slide MO-123", None, True),
            ("MO and FH heatmaps", None, True),
            ("Return a heatmap", "full_harness", True),
            ("Return a mask overlay", "model_only", False),
        ):
            with self.subTest(query=query, workflow=workflow):
                request = {**self.request, "query": query, "workflow": workflow}
                self.assertTrue(task_intake(request)["region_proposal_full_review_required"])
                routed = task_intake(request, legacy=True)
                self.assertTrue(routed["region_proposal_required"])
                self.assertEqual(routed["region_proposal_full_review_required"], needs_review)
        without_plan = {key: value for key, value in self.plan.items() if key != "region_proposal"}
        evidence(self.root, "no_region_plan.json", without_plan)
        with self.assertRaisesRegex(gate.GateError, "Freeze a region_proposal plan"):
            gate.freeze(self.root, self.root / "no_region_plan.json", self.registry)

    def test_model_only_passes_but_unreviewed_full_fails_cli_and_run_gate(self):
        for arm in ("model_only", "plain"):
            with self.subTest(arm=arm):
                self.assertEqual(self.cli("--arm", arm)[1]["status"], "PLAIN_REGION_PROPOSAL_VERIFIED")
        self.write_full([])
        code, result = self.cli()
        self.assertEqual(code, 1)
        self.assertIn("Review incomplete", result["reason"])
        manifest = dict(method_plan_sha256=self.frozen["plan_sha256"], source_digest=self.plan["source_digest"],
                        routing={"requested_endpoints": ["synthetic normal"]},
                        inference={"actual_output_labels": ["normal"],
                                   "trained_artifact_sha256": self.plan["inference_model"]["sha256"]})
        with patch.object(gate, "DEFAULT_REGISTRY", self.registry):
            errors = []
            gate.verify_method(self.root, errors, manifest)
            self.assertIn("Review incomplete", errors[0])

    def test_review_requires_all_recovery_candidates_and_retained_images(self):
        y, x = np.where(self.mask)
        self.write_full([{**self.field, "core_px": [int(x.min()), int(y.min()), int(x.max() + 1), int(y.max() + 1)]}])
        self.assertRegex(self.cli()[1]["reason"], r"0 proposed and [1-9][0-9]* recovery pixels unreviewed")
        self.write_full([{key: value for key, value in self.field.items() if key != "memory"}])
        self.assertEqual(self.cli()[0], 1)

    def test_completed_no_edit_review_and_localized_edits_pass(self):
        self.write_full([self.field])
        self.assertEqual(self.cli()[1]["status"], "FULL_REGION_PROPOSAL_VERIFIED")
        self.write_full([{**self.field, "decision": "trim_and_add"}], excluded=self.mask, added=self.recovery)
        self.assertEqual(self.cli()[1]["added_pixels"], int(self.recovery.sum()))
        self.write_full([self.field], added=self.recovery)
        self.assertIn("reviewed add decision", self.cli()[1]["reason"])

    def test_full_requires_its_own_heatmap(self):
        reviewed = self.write_full([self.field])
        reviewed["heatmap"] = self.plain["heatmap"]
        evidence(self.root, region.FULL_RECORD, reviewed)
        self.assertIn("separate continuous heatmap", self.cli()[1]["reason"])

    def test_incorrect_scores_and_a_repainted_heatmap_are_rejected(self):
        np.savez(self.root / "plain.npz", blend=self.blend, scores=self.scores / 2)
        self.plain["layers"] = self.ref("plain.npz")
        evidence(self.root, region.PLAIN_RECORD, self.plain)
        self.assertIn("Incorrect worker contextual scores", self.cli("--arm", "model_only")[1]["reason"])
        np.savez(self.root / "plain.npz", blend=self.blend, scores=self.scores)
        self.plain["layers"] = self.ref("plain.npz")
        Image.new("RGB", self.raster["size"], (255, 0, 0)).save(self.root / "plain-heatmap.png")
        self.plain["heatmap"] = self.ref("plain-heatmap.png")
        evidence(self.root, region.PLAIN_RECORD, self.plain)
        self.assertIn("Heatmap pixels differ", self.cli("--arm", "model_only")[1]["reason"])

    def test_ties_use_one_based_ranks_and_single_grid_rank_is_preserved(self):
        a = np.array([[1., 1., 5., 100.]])
        va = np.array([[True, True, True, False]])
        vb = np.array([[False, False, False, True]])
        support, blend, *_ = region.proposal_scores(a, a, va, vb, [10, 10])
        np.testing.assert_array_equal(support, np.ones_like(va))
        np.testing.assert_array_equal(blend, [[.5, .5, 1., 1.]])

    def test_heatmap_cutoff_color_and_unscored_pixel(self):
        base = np.zeros((1, 3, 3), dtype=np.uint8)
        scores = np.array([[.875, 0., 1.]])
        visible = np.array([[True, True, False]])
        np.testing.assert_array_equal(region.render_heatmap(base, scores, visible),
                                      [[[158, 79, 0], [0, 0, 158], [0, 0, 0]]])


class WholeScopeReviewTests(RegionProposalFixture):
    survey_mpp = [80, 80]

    def setUp(self):
        super().setUp()
        overview = self.root / "survey.png"
        size = [15, 9]
        Image.new("RGB", size, (115, 110, 90)).save(overview)
        image = self.ref(overview.name)
        memory = gate.read(self.root / "memory.json")
        memory.update(output_size=size, output_mpp=self.survey_mpp, input_file=image["path"], input_sha256=image["sha256"])
        self.survey = {**self.field, "mpp": self.survey_mpp, "image": image,
                       "memory": evidence(self.root, "survey-memory.json", memory),
                       "decision": "survey", "observation": "Survey covers the requested scope."}

    def addition_outside_recovery(self):
        eligible = self.support & ~self.mask & ~self.recovery & (self.blend >= region.CUTOFF)
        y, x = map(int, np.argwhere(eligible)[0])
        changed = np.zeros_like(self.mask)
        changed[y, x] = True
        return changed, [x, y, x + 1, y + 1]

    def test_survey_covers_the_scope_without_exhaustive_detail(self):
        self.write_full([self.survey])
        code, result = self.cli()
        self.assertEqual(code, 0, result)
        self.assertEqual(result["reviewed_pixels"], self.mask.size)
        self.assertEqual(result["detail_reviewed_pixels"], 0)

        self.write_full([{**self.survey, "core_px": [0, 0, 29, 18]}])
        self.assertIn("18 requested pixels unsurveyed", self.cli()[1]["reason"])

    def test_detail_supports_addition_outside_the_recovery_set(self):
        added, core = self.addition_outside_recovery()
        self.write_full([self.survey, {**self.field, "core_px": core, "decision": "add"}], added=added)
        code, result = self.cli()
        self.assertEqual(code, 0, result)
        self.assertEqual(result["detail_reviewed_pixels"], 1)
        self.assertEqual(result["added_outside_recovery_pixels"], 1)

    def test_additions_require_both_model_scores_and_a_detail_decision(self):
        added, core = self.addition_outside_recovery()
        self.write_full([self.survey], added=added)
        self.assertIn("reviewed add decision", self.cli()[1]["reason"])
        self.write_full([{**self.survey, "decision": "add"}], added=added)
        self.assertIn("coarser than the frozen review scale", self.cli()[1]["reason"])

        unsupported = (self.blend < region.CUTOFF) & ~self.mask
        self.assertTrue(unsupported.any())
        self.write_full([self.survey, {**self.field, "decision": "add"}], added=unsupported)
        self.assertIn("model-supported pixels", self.cli()[1]["reason"])


class ModelScoreProposalTests(RegionProposalFixture):
    survey_mpp = [80, 80]
    score_method = "model_score"
    legacy_heatmap = False

    def test_fixed_cutoff_preserves_scores_and_coverage(self):
        original = np.array([[.9, .8, .6, .2, np.nan, np.nan]])
        shifted = np.array([[np.nan, .6, .2, np.nan, .9, np.nan]])
        va = np.isfinite(original)
        vb = np.isfinite(shifted)
        support, blend, scores, mask, recovery = region.model_scores(original, shifted, va, vb, .5, .3)
        np.testing.assert_array_equal(support, [[True, True, True, True, True, False]])
        np.testing.assert_allclose(scores, [[.9, .7, .4, .2, .9, 0.]])
        np.testing.assert_array_equal(scores, blend)
        np.testing.assert_array_equal(mask, [[True, True, False, False, True, False]])
        np.testing.assert_array_equal(recovery, [[False, False, True, False, False, False]])
        all_positive = np.full((4, 4), .8)
        _, _, _, mask, recovery = region.model_scores(
            all_positive, np.zeros_like(all_positive), np.ones_like(all_positive, bool),
            np.zeros_like(all_positive, bool), .5)
        self.assertTrue(mask.all())
        self.assertFalse(recovery.any())

    def test_model_score_model_only_and_full_verification(self):
        self.assertEqual(self.frozen["plan"]["region_proposal"]["visualization"], "mask_overlay")
        code, result = self.cli("--arm", "model_only")
        self.assertEqual(code, 0, result)
        self.assertEqual(result["overlay"], self.plain["overlay"])
        self.assertGreater(self.recovery.sum(), 0)
        reviewed = self.write_full([{**self.field, "decision": "trim_and_add"}],
                                   excluded=self.mask, added=self.recovery)
        code, result = self.cli()
        self.assertEqual(code, 0, result)
        self.assertEqual(result["overlay"], reviewed["overlay"])
        self.assertFalse(list(self.root.glob("*heatmap*.png")))
        self.assertEqual(result["added_pixels"], int(self.recovery.sum()))
        with np.load(self.root / "full.npz") as layers:
            np.testing.assert_array_equal(layers["scores"], self.scores)
        unsupported = self.support & ~self.mask & ~self.recovery
        self.assertTrue(unsupported.any())
        self.write_full([{**self.field, "decision": "add"}], added=unsupported)
        self.assertIn("model-supported pixels", self.cli()[1]["reason"])

    def test_overlay_marks_only_mask_pixels(self):
        base = np.array([[[100, 120, 80], [100, 120, 80]]], dtype=np.uint8)
        np.testing.assert_array_equal(region.render_mask_overlay(base, np.array([[True, False]])),
                                      [[[162, 72, 48], [100, 120, 80]]])

    def test_model_only_rejects_an_overlay_with_extra_color_or_no_overlay(self):
        overlay = region.render_mask_overlay(self.base, self.mask)
        overlay[~self.mask] = 0
        Image.fromarray(overlay).save(self.root / "plain-overlay.png")
        self.plain["overlay"] = self.ref("plain-overlay.png")
        evidence(self.root, region.PLAIN_RECORD, self.plain)
        self.assertIn("Overlay pixels differ", self.cli("--arm", "model_only")[1]["reason"])

        del self.plain["overlay"]
        evidence(self.root, region.PLAIN_RECORD, self.plain)
        self.assertIn("missing its overlay reference", self.cli("--arm", "model_only")[1]["reason"])

    def test_full_harness_rejects_the_baseline_overlay_after_editing_the_mask(self):
        reviewed = self.write_full([{**self.field, "decision": "trim"}], excluded=self.mask)
        reviewed["overlay"] = self.plain["overlay"]
        evidence(self.root, region.FULL_RECORD, reviewed)
        self.assertIn("Overlay pixels differ", self.cli()[1]["reason"])

    def test_new_bundle_rejects_a_heatmap_reference(self):
        self.plain["heatmap"] = self.plain["overlay"]
        evidence(self.root, region.PLAIN_RECORD, self.plain)
        self.assertIn("Mask overlay records must omit heatmaps", self.cli("--arm", "model_only")[1]["reason"])

    def test_missing_or_out_of_range_cutoffs_and_scores_rejected(self):
        for invalid in ({"cutoff": None}, {"cutoff": 1.2}, {"review_cutoff": .6}):
            plan = {**self.plan, "region_proposal": {**self.raster, **invalid}}
            with self.assertRaises(gate.GateError):
                region.validate_plan(plan, True)
        with self.assertRaisesRegex(gate.GateError, "Executed model scores"):
            region.model_scores(np.array([[1.2]]), np.zeros((1, 1)),
                                np.ones((1, 1), bool), np.zeros((1, 1), bool), .5)


if __name__ == "__main__":
    unittest.main()
