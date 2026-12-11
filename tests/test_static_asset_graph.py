import gzip
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tarfile
import unittest
from unittest.mock import patch

from classroom_app import frontend_assets
from classroom_app.services.deployment_cache_service import static_asset_cache_control
from tools.publish_static_assets import (
    apply_prune,
    plan_prune,
    publish_static_assets,
    seed_legacy_vite_assets,
)


class _BuildError(subprocess.CalledProcessError):
    def __str__(self) -> str:
        base = super().__str__()
        tail = (self.stderr or "").strip()[-2000:]
        return f"{base}\n--- stderr ---\n{tail}" if tail else base


ROOT = Path(__file__).resolve().parents[1]


class StaticAssetGraphTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "static"
        files = {
            "js/first.js": "import './auth.js?v=old'; export { toast } from './ui.js?v=one';\n",
            "js/second.js": "import './auth.js?v=other'; export { toast } from './ui.js?v=two';\n",
            "js/auth.js": "globalThis.authLoads = (globalThis.authLoads || 0) + 1;\n",
            "js/ui.js": "export const toast = () => 'ok';\n",
            "js/owned.js": "export const css = '/static/js/ui.js';\n",
            "js/bom.js": "﻿import './auth.js';\nexport const bom = true;\n",
            "js/lazy/index.js": "export const load = name => import(`./${name}.js`);\n",
            "js/lazy/one.js": "export const one = 1;\n",
            "css/tailwind-app.css": "@font-face {src:url('../fonts/local.woff2')}" + "\n/* padding */" * 100,
            "fonts/local.woff2": "sample-font",
            "css/ui-system.src.css": "not-published",
            "js/example.test.js": "not-published",
            "img/life_tips/live.png": "user-managed-media",
            "dist/assets/shell-abcdefgh.js": "// built Vite chunk\n",
            "dist/manifest.json": json.dumps({"shell": {"file": "assets/shell-abcdefgh.js"}}),
            "vendor/manifest.json": json.dumps({"tailwind_app": {"path": "css/tailwind-app.css"}}),
        }
        for name, content in files.items():
            destination = self.root / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(content, encoding="utf-8")
        self.build()
        frontend_assets.load_static_asset_graph.cache_clear()
        frontend_assets.load_frontend_asset_manifest.cache_clear()
        frontend_assets.load_vite_manifest.cache_clear()

    def tearDown(self):
        frontend_assets.load_static_asset_graph.cache_clear()
        frontend_assets.load_frontend_asset_manifest.cache_clear()
        frontend_assets.load_vite_manifest.cache_clear()
        self.temporary.cleanup()

    def build(self):
        result = subprocess.run(
            ["node", str(ROOT / "tools/build_static_assets.mjs"), str(self.root)],
            cwd=ROOT, capture_output=True, text=True,
        )
        if result.returncode != 0:
            raise _BuildError(
                result.returncode, result.args, output=result.stdout, stderr=result.stderr,
            )
        return json.loads((self.root / "assets/manifest.json").read_text(encoding="utf-8"))

    def test_snapshot_is_deterministic_and_preserves_relative_graph_and_gzip(self):
        first = self.build()
        os.utime(self.root / "js/ui.js", (1, 1))
        second = self.build()
        self.assertEqual(first, second)
        read = lambda name: (self.root / first["entries"][name]).read_bytes()
        # Imports now resolve to the dependency's own content hash.
        self.assertIn(
            f"/static/assets/{first['fileHashes']['js/auth.js']}/js/auth.js",
            read("js/first.js").decode(),
        )
        self.assertNotIn("?v=", read("js/second.js").decode())
        css_name = "css/tailwind-app.css"
        css = read(css_name)
        self.assertEqual(css, gzip.decompress((self.root / (first["entries"][css_name] + ".gz")).read_bytes()))
        self.assertIn(
            f"/static/assets/{first['fileHashes']['fonts/local.woff2']}/fonts/local.woff2",
            css.decode(),
        )
        self.assertTrue((self.root / first["entries"]["fonts/local.woff2"]).is_file())
        for excluded in ("img/life_tips/live.png", "css/ui-system.src.css", "js/example.test.js"):
            self.assertNotIn(excluded, first["entries"])

    def test_editing_one_module_republishes_only_it_and_its_importers(self):
        first = self.build()
        (self.root / "js/ui.js").write_text("export const toast = () => 'new';", encoding="utf-8")
        second = self.build()
        # The importer and its dependency rotate together (including runtime-owned references).
        self.assertNotEqual(first["entries"]["js/ui.js"], second["entries"]["js/ui.js"])
        self.assertNotEqual(first["entries"]["js/first.js"], second["entries"]["js/first.js"])
        self.assertNotEqual(first["entries"]["js/owned.js"], second["entries"]["js/owned.js"])
        # Unrelated files keep their immutable URL — this is the whole point of
        # the per-file graph: a one-file release must not invalidate the rest.
        self.assertEqual(first["entries"]["js/auth.js"], second["entries"]["js/auth.js"])
        self.assertEqual(first["entries"]["fonts/local.woff2"], second["entries"]["fonts/local.woff2"])
        self.assertEqual(first["entries"]["css/tailwind-app.css"], second["entries"]["css/tailwind-app.css"])
        untouched = set(second["entries"]) - {"js/ui.js", "js/first.js", "js/second.js", "js/owned.js"}
        for name in untouched:
            self.assertEqual(first["entries"][name], second["entries"][name], name)

    def test_runtime_owned_reference_is_a_real_graph_edge(self):
        """A '/static/js/...' string is rewritten to a hash, so it must also
        count as a dependency — otherwise the owner keeps its URL while its
        bytes change and the publisher aborts on an immutable collision."""
        first = self.build()
        (self.root / "js/ui.js").write_text("export const toast = () => 'changed';", encoding="utf-8")
        second = self.build()
        self.assertNotEqual(first["entries"]["js/owned.js"], second["entries"]["js/owned.js"])

    def test_leading_bom_does_not_hide_the_first_import(self):
        manifest = self.build()
        built = (self.root / manifest["entries"]["js/bom.js"]).read_bytes()
        self.assertFalse(built.startswith(b"\xef\xbb\xbf"), "output should not keep a BOM")
        text = built.decode("utf-8")
        self.assertNotIn("'./auth.js'", text)
        self.assertIn(f"/static/assets/{manifest['fileHashes']['js/auth.js']}/js/auth.js", text)

    def test_template_dynamic_import_publishes_its_directory_together(self):
        (self.root / "js/lazy/two.js").write_text("import { one } from './one.js?v=1';\nexport const two = one + 1;\n", encoding="utf-8")
        manifest = self.build()
        index_dir = manifest["entries"]["js/lazy/index.js"].split("/js/lazy/")[0]
        sibling_dir = manifest["entries"]["js/lazy/one.js"].split("/js/lazy/")[0]
        self.assertEqual(index_dir, sibling_dir, "lazy siblings must share one hash directory")
        self.assertIn("import(`./${name}.js`)", (self.root / manifest["entries"]["js/lazy/index.js"]).read_text())
        # Same-hash relative imports stay compact relative specifiers (no ?v=).
        built_two = (self.root / manifest["entries"]["js/lazy/two.js"]).read_text()
        self.assertIn("'./one.js'", built_two)
        self.assertNotIn("?v=", built_two)

    def test_legacy_island_modules_registry_covers_all_typescript_callers(self):
        found: set[str] = set()
        pattern = re.compile(r"legacyModuleUrl\(\s*['\"]([^'\"]+)['\"]\s*\)")
        for ts_file in (ROOT / "frontend" / "src").rglob("*.ts*"):
            found.update(pattern.findall(ts_file.read_text(encoding="utf-8")))
        self.assertTrue(found, "Expected legacyModuleUrl() callers in frontend/src")
        missing = sorted(found - set(frontend_assets.LEGACY_ISLAND_MODULES))
        self.assertEqual([], missing, f"Missing from LEGACY_ISLAND_MODULES: {missing}")

    def test_legacy_module_urls_maps_built_graph_and_handles_missing_graph(self):
        manifest = self.build()
        with patch.object(frontend_assets, "STATIC_DIR", self.root), patch.object(
            frontend_assets, "ASSET_MANIFEST_PATH", self.root / "vendor/manifest.json"
        ):
            mapping = frontend_assets.legacy_module_urls()
            self.assertEqual(mapping["ui.js"], "/static/" + manifest["entries"]["js/ui.js"])
            self.assertNotIn("chat.js", mapping)
            (self.root / "assets/manifest.json").unlink()
            frontend_assets.load_static_asset_graph.cache_clear()
            self.assertEqual({}, frontend_assets.legacy_module_urls())

    def test_child_only_change_versions_parent_and_retains_previous_graph(self):
        first = self.build()
        old_parent = self.root / first["entries"]["js/first.js"]
        old_content = old_parent.read_bytes()
        (self.root / "js/ui.js").write_text("export const toast = () => 'new';", encoding="utf-8")
        second = self.build()
        self.assertNotEqual(first["revision"], second["revision"])
        self.assertNotEqual(first["entries"]["js/first.js"], second["entries"]["js/first.js"])
        self.assertEqual(old_content, old_parent.read_bytes())

    def test_aliases_and_manifest_caches_rotate_with_deployment_release(self):
        with patch.object(frontend_assets, "STATIC_DIR", self.root), patch.object(
            frontend_assets, "ASSET_MANIFEST_PATH", self.root / "vendor/manifest.json"
        ), patch.dict(os.environ, {"LANSHARE_RELEASE_ID": "release-a"}):
            before = frontend_assets.asset_url("tailwind_app")
            self.assertEqual(before, frontend_assets.asset_url("css/tailwind-app.css"))
            self.assertNotIn("?v=", before)
            (self.root / "css/tailwind-app.css").write_text("body {color:red}", encoding="utf-8")
            self.build()
            with patch.dict(os.environ, {"LANSHARE_RELEASE_ID": "release-b"}):
                after = frontend_assets.asset_url("tailwind_app")
                self.assertNotEqual(before, after)
                self.assertRegex(after, r"^/static/assets/[a-f0-9]{64}/css/tailwind-app\.css$")

    def test_warmed_release_graph_never_stats_original_sources_for_aliases_or_paths(self):
        with patch.object(frontend_assets, "STATIC_DIR", self.root), patch.object(
            frontend_assets, "ASSET_MANIFEST_PATH", self.root / "vendor/manifest.json"
        ), patch.dict(os.environ, {"LANSHARE_RELEASE_ID": "immutable-release"}):
            alias = frontend_assets.asset_url("tailwind_app")
            script = frontend_assets.asset_url("js/ui.js")
            with patch.object(Path, "stat", side_effect=AssertionError("a validated release URL needs no stat")):
                self.assertEqual(alias, frontend_assets.asset_url("tailwind_app"))
                self.assertEqual(alias, frontend_assets.asset_url("css/tailwind-app.css"))
                self.assertEqual(script, frontend_assets.asset_url("static/js/ui.js"))

    def test_invalid_source_paths_still_fail_before_asset_resolution(self):
        with patch.object(frontend_assets, "STATIC_DIR", self.root), patch.object(
            frontend_assets, "ASSET_MANIFEST_PATH", self.root / "vendor/manifest.json"
        ):
            for value in ("../secret.js", "js/../../secret.js", "static/../secret.js"):
                with self.subTest(path=value), self.assertRaisesRegex(ValueError, "Invalid static asset path"):
                    frontend_assets.asset_url(value)

    def test_missing_or_escaping_hashed_target_never_falls_back_to_original_source(self):
        manifest = self.build()
        (self.root / manifest["entries"]["js/ui.js"]).unlink()
        with patch.object(frontend_assets, "STATIC_DIR", self.root), patch.object(
            frontend_assets, "ASSET_MANIFEST_PATH", self.root / "vendor/manifest.json"
        ):
            with self.assertRaisesRegex(FileNotFoundError, "dependency missing"):
                frontend_assets.asset_url("js/ui.js")
            manifest["entries"]["js/ui.js"] = "assets/escape.js"
            (self.root / "assets/manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            frontend_assets.load_static_asset_graph.cache_clear()
            with self.assertRaisesRegex(ValueError, "escapes its revision"):
                frontend_assets.asset_url("js/ui.js")

    def test_no_graph_fallback_keeps_live_file_revisions_and_missing_media_contract(self):
        (self.root / "assets/manifest.json").unlink()
        with patch.object(frontend_assets, "STATIC_DIR", self.root), patch.object(
            frontend_assets, "ASSET_MANIFEST_PATH", self.root / "vendor/manifest.json"
        ), patch.dict(os.environ, {"LANSHARE_RELEASE_ID": "dev"}):
            source = self.root / "js/ui.js"
            before = frontend_assets.asset_url("js/ui.js")
            stamp = int(source.stat().st_mtime) + 5
            os.utime(source, (stamp, stamp))
            self.assertEqual(f"/static/js/ui.js?v={stamp}", frontend_assets.asset_url("js/ui.js"))
            self.assertNotEqual(before, frontend_assets.asset_url("js/ui.js"))
            self.assertEqual("/static/img/missing.png", frontend_assets.asset_url("img/missing.png"))

    def test_dev_rebuild_rotates_graph_without_a_release_change(self):
        with patch.object(frontend_assets, "STATIC_DIR", self.root), patch.object(
            frontend_assets, "ASSET_MANIFEST_PATH", self.root / "vendor/manifest.json"
        ), patch.dict(os.environ, {"LANSHARE_RELEASE_ID": "dev"}):
            before = frontend_assets.asset_url("js/ui.js")
            (self.root / "js/ui.js").write_text("export const toast = () => 'hot update';", encoding="utf-8")
            manifest = self.build()
            self.assertEqual("/static/" + manifest["entries"]["js/ui.js"], frontend_assets.asset_url("js/ui.js"))
            self.assertNotEqual(before, frontend_assets.asset_url("js/ui.js"))

    def test_unbuilt_sources_revalidate_and_malformed_hashes_are_not_immutable(self):
        manifest = self.build()
        hashed = manifest["entries"]["js/ui.js"]
        self.assertIn("immutable", static_asset_cache_control(hashed))
        for path in ["js/ui.js?v=manual", "assets/manifest.json", "assets/short/js/ui.js",
                     hashed.replace("/js/ui.js", "/../ui.js")]:
            self.assertNotIn("immutable", static_asset_cache_control(path))

    def test_present_manifest_never_silently_mixes_an_unbuilt_code_entry(self):
        (self.root / "js/late.js").write_text("export const late = true;", encoding="utf-8")
        with patch.object(frontend_assets, "STATIC_DIR", self.root), patch.object(
            frontend_assets, "ASSET_MANIFEST_PATH", self.root / "vendor/manifest.json"
        ):
            with self.assertRaisesRegex(FileNotFoundError, "absent from the built graph"):
                frontend_assets.asset_url("js/late.js")
            self.assertEqual("/static/img/missing.png", frontend_assets.asset_url("img/missing.png"))

    def test_missing_relative_module_fails_build_before_publishing_manifest(self):
        before = (self.root / "assets/manifest.json").read_bytes()
        (self.root / "js/ui.js").write_text("import './missing.js';", encoding="utf-8")
        with self.assertRaises(subprocess.CalledProcessError):
            self.build()
        self.assertEqual(before, (self.root / "assets/manifest.json").read_bytes())

    def test_publisher_retains_old_graph_and_rejects_immutable_collisions(self):
        output = Path(self.temporary.name) / "published"
        first = self.build()
        self.assertGreater(publish_static_assets(self.root, output), 0)
        self.assertEqual(0, publish_static_assets(self.root, output))
        (self.root / "js/ui.js").write_text("export const toast = () => 'new';", encoding="utf-8")
        self.build()
        self.assertGreater(publish_static_assets(self.root, output), 0)
        self.assertTrue((output / first["entries"]["js/ui.js"]).is_file())
        self.assertFalse((output / "img").exists())
        current = self.build()
        (output / current["entries"]["js/ui.js"]).write_text("corrupt", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "collision"):
            publish_static_assets(self.root, output)

    def test_vite_manifest_cache_uses_release_id(self):
        with patch.object(frontend_assets, "VITE_DIST_DIR", self.root / "dist"), patch.object(
            frontend_assets, "VITE_MANIFEST_PATH", self.root / "dist/manifest.json"
        ), patch.dict(os.environ, {"LANSHARE_RELEASE_ID": "vite-a"}):
            self.assertIn("shell", frontend_assets.load_vite_manifest())
            (self.root / "dist/manifest.json").write_text("{}", encoding="utf-8")
            with patch.dict(os.environ, {"LANSHARE_RELEASE_ID": "vite-b"}):
                self.assertEqual({}, frontend_assets.load_vite_manifest())

    def test_first_upgrade_seeds_pre_graph_vite_chunks_before_publishing_new_image(self):
        output = Path(self.temporary.name) / "first-upgrade-volume"
        old_chunk = b"export const release = 'pre-S0';"
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as archive:
            member = tarfile.TarInfo("./assets/lazy-oldhash123.js")
            member.size = len(old_chunk)
            archive.addfile(member, io.BytesIO(old_chunk))
        stream.seek(0)
        # The old image has no native graph manifest or publisher at all.
        self.assertEqual(1, seed_legacy_vite_assets(stream, output))
        publish_static_assets(self.root, output)
        self.assertEqual(old_chunk, (output / "dist/assets/lazy-oldhash123.js").read_bytes())
        self.assertTrue((output / "dist/assets/shell-abcdefgh.js").is_file())
        self.assertTrue((output / self.build()["entries"]["js/ui.js"]).is_file())

    def test_legacy_seed_rejects_archive_escape_and_links(self):
        for name, kind in [("../escape-12345678.js", tarfile.REGTYPE), ("link-12345678.js", tarfile.SYMTYPE)]:
            with self.subTest(name=name):
                stream = io.BytesIO()
                with tarfile.open(fileobj=stream, mode="w") as archive:
                    member = tarfile.TarInfo(name)
                    member.type = kind
                    member.linkname = "../protected"
                    archive.addfile(member)
                stream.seek(0)
                with self.assertRaises(ValueError):
                    seed_legacy_vite_assets(stream, Path(self.temporary.name) / "rejected")
        self.assertFalse((Path(self.temporary.name) / "rejected").exists())

    def test_legacy_seed_cannot_claim_success_for_an_empty_export(self):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w"):
            pass
        stream.seek(0)
        with self.assertRaisesRegex(ValueError, "no recognizable"):
            seed_legacy_vite_assets(stream, Path(self.temporary.name) / "empty-export")


    def test_release_history_and_safe_pruning(self):
        output = Path(self.temporary.name) / "published-prune"
        m1 = self.build()
        publish_static_assets(self.root, output)
        # Republishing the same revision updates in place rather than duplicating.
        publish_static_assets(self.root, output)
        history = json.loads((output / "assets/releases.json").read_text(encoding="utf-8"))
        self.assertEqual(1, len(history["releases"]))

        (self.root / "js/ui.js").write_text("export const toast = () => 'v2';", encoding="utf-8")
        m2 = self.build()
        publish_static_assets(self.root, output)
        history = json.loads((output / "assets/releases.json").read_text(encoding="utf-8"))
        self.assertEqual(2, len(history["releases"]))

        with self.assertRaisesRegex(ValueError, "keep"):
            plan_prune(output, keep=1)

        (self.root / "js/ui.js").write_text("export const toast = () => 'v3';", encoding="utf-8")
        m3 = self.build()
        publish_static_assets(self.root, output)

        # Untracked manual directory with a 64-hex name must never be touched.
        manual_digest = "f" * 64
        manual_file = output / "assets" / manual_digest / "js" / "manual.js"
        manual_file.parent.mkdir(parents=True, exist_ok=True)
        manual_file.write_text("export const manual = true;", encoding="utf-8")

        m1_only_dir = m1["fileHashes"]["js/ui.js"]
        shared_dir = m1["fileHashes"]["js/auth.js"]
        self.assertEqual(shared_dir, m2["fileHashes"]["js/auth.js"])
        self.assertEqual(shared_dir, m3["fileHashes"]["js/auth.js"])
        self.assertNotIn(m1_only_dir, {m2["fileHashes"]["js/ui.js"], m3["fileHashes"]["js/ui.js"]})

        dry_plan = plan_prune(output, keep=2)
        self.assertEqual("dry-run", dry_plan["mode"])
        planned_dirs = {item["directory"] for item in dry_plan["candidates"]}
        self.assertIn(m1_only_dir, planned_dirs)
        self.assertNotIn(shared_dir, planned_dirs)
        self.assertNotIn(manual_digest, planned_dirs)
        self.assertTrue((output / "assets" / m1_only_dir).is_dir())

        applied = apply_prune(output, keep=2)
        self.assertEqual("apply", applied["mode"])
        self.assertIn(m1_only_dir, applied["deleted"])
        self.assertFalse((output / "assets" / m1_only_dir).exists())
        self.assertTrue((output / "assets" / shared_dir).is_dir())
        self.assertTrue(manual_file.is_file())
        self.assertTrue((output / "dist" / "assets" / "shell-abcdefgh.js").is_file())
        history_after = json.loads((output / "assets/releases.json").read_text(encoding="utf-8"))
        self.assertEqual([m2["revision"], m3["revision"]], [r["revision"] for r in history_after["releases"]])


if __name__ == "__main__":
    unittest.main()
