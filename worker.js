const indexURL = "https://cdn.jsdelivr.net/pyodide/v0.29.3/full/";
const sources = ["phoenix_to_beam.py", "menu-map.json", "adapter-tic-tac-toe.js", "adapter-tic-tac-toe.png"];
let runtimePromise;

async function startRuntime() {
  importScripts(indexURL + "pyodide.js");
  const runtime = await loadPyodide({ indexURL });
  await Promise.all([
    runtime.loadPackage("pillow"),
    (async () => {
      runtime.FS.mkdirTree("/converter");
      await Promise.all(sources.map(async name => {
        const sourceURL = new URL(name, self.location.href);
        sourceURL.search = self.location.search;
        const response = await fetch(sourceURL);
        if (!response.ok) throw new Error("Could not load " + name + ".");
        runtime.FS.writeFile("/converter/" + name, new Uint8Array(await response.arrayBuffer()));
      }));
    })()
  ]);
  runtime.runPython(`
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, "/converter")
from phoenix_to_beam import convert_bundle, default_output
`);
  return runtime;
}

self.onmessage = async ({ data }) => {
  try {
    runtimePromise ||= startRuntime();
    const runtime = await runtimePromise.catch(error => {
      runtimePromise = undefined;
      throw new Error("The browser converter could not start. Reload and try again. " + error.message);
    });
    self.postMessage({ type: "working" });
    const fs = runtime.FS;
    const assets = [
      ["/tmp/phoenix-input", data.input],
      ["/tmp/custom-icon.png", data.icon],
      ["/tmp/custom-map.json", data.menuMap]
    ];
    try {
      for (const [path, bytes] of assets) {
        if (bytes) fs.writeFile(path, new Uint8Array(bytes));
      }
      runtime.globals.set("_web_options", JSON.stringify({
        ...data.options,
        icon: data.icon ? "/tmp/custom-icon.png" : null,
        menu_map: data.menuMap ? "/tmp/custom-map.json" : null
      }));
      const metadata = JSON.parse(runtime.runPython(`
def _convert_for_web(options):
    opts = SimpleNamespace(**json.loads(options))
    for key in ("icon", "menu_map"):
        path = getattr(opts, key)
        if path:
            setattr(opts, key, Path(path))
    try:
        archive, manifest, warnings = convert_bundle(Path("/tmp/phoenix-input").read_bytes(), opts)
        Path("/tmp/beam-result.zip").write_bytes(archive)
        return json.dumps({
            "manifest": manifest,
            "warnings": warnings,
            "filename": default_output(Path("phoenix"), manifest).name,
        })
    except Exception as error:
        return json.dumps({"error": str(error)})

_convert_for_web(_web_options)
`));
      if (metadata.error !== undefined) throw new Error(metadata.error || "The package could not be converted.");
      const zip = fs.readFile("/tmp/beam-result.zip").slice().buffer;
      self.postMessage({ type: "ready", metadata, zip }, [zip]);
    } finally {
      runtime.globals.delete("_web_options");
      for (const path of [...assets.map(asset => asset[0]), "/tmp/beam-result.zip"]) {
        if (fs.analyzePath(path).exists) fs.unlink(path);
      }
    }
  } catch (error) {
    self.postMessage({ type: "error", message: error.message || "The package could not be converted." });
  }
};
