import io
import json
import tarfile
import unittest
import zipfile
from types import SimpleNamespace

from phoenix_to_beam import ConversionError, convert_bundle


class SkillArchiveTests(unittest.TestCase):
    def convert(self, files, *, zip_format=False):
        raw = io.BytesIO()
        if zip_format:
            with zipfile.ZipFile(raw, "w") as archive:
                for name, data in files.items():
                    archive.writestr(name, data)
        else:
            with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                for name, data in files.items():
                    member = tarfile.TarInfo(name)
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
        opts = SimpleNamespace(name=None, entry=None, package_name=None, icon=None,
                               phrase=[], menu_map=None, icon_size=None, strict=False)
        return convert_bundle(raw.getvalue(), opts)

    def test_app_json_only_export(self):
        app = {"entry": "game.js", "version": "1.2.0", "launchNames": ["play checkers"]}
        source = b"const BeSkill = require('@be/be-framework').BeSkill; module.exports = class extends BeSkill {};"
        bundle, manifest, _ = self.convert({
            "outer/skill/app.json": json.dumps(app).encode(),
            "outer/skill/game.js": source,
            "outer/README.txt": b"Archive notes",
        }, zip_format=True)
        self.assertEqual(manifest["type"], "skill")
        with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
            self.assertEqual(archive.read("game.js"), source)
            self.assertEqual(json.loads(archive.read("package.json"))["main"], "game.js")
            self.assertNotIn("README.txt", archive.namelist())

    def test_native_services_reported_without_package_json(self):
        app = {"entry": "entry.js", "version": "1.0.1", "permissions": ["network", "local-control"],
               "storageKeys": ["preferences"]}
        with self.assertRaisesRegex(ConversionError, r"Manual port required.*storage.*local-control, network"):
            self.convert({"app.json": json.dumps(app).encode(), "entry.js": b"exports.create = function() {}"})

    def test_ambiguous_manifests_are_rejected(self):
        with self.assertRaisesRegex(ConversionError, "multiple Phoenix skill manifests"):
            self.convert({"one/app.json": b"{}", "two/app.json": b"{}"})


if __name__ == "__main__":
    unittest.main()
