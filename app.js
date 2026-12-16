const $ = id => document.getElementById(id);
const form = $("converter");
const picker = $("source");
const drop = $("drop");
const status = $("status");
const result = $("result");
const download = $("download");
const button = $("convert");
const MAX_BYTES = 32 * 1024 * 1024;
let selected;
let worker;
let pending = false;
let zipURL;

function setStatus(text = "", error = false) {
  status.textContent = text;
  status.classList.toggle("error", error);
  status.hidden = !text;
}

function setPending(value) {
  pending = value;
  form.setAttribute("aria-busy", String(value));
  button.disabled = value || !selected;
  picker.disabled = value;
  button.textContent = value ? "Converting…" : "Convert to BEam";
}

function clearResult() {
  result.hidden = true;
  if (zipURL) URL.revokeObjectURL(zipURL);
  zipURL = undefined;
  download.removeAttribute("href");
}

function selectFile(file) {
  if (pending) return;
  clearResult();
  selected = file && file.size && file.size <= MAX_BYTES ? file : undefined;
  $("file-name").textContent = selected ? selected.name : "Choose a Phoenix export";
  if (selected) $("file-hint").textContent = `${(selected.size / 1024).toFixed(1)} KB · Choose another file to replace it`;
  else $("file-hint").textContent = "Drop a file here or browse. Up to 32 MB.";
  button.disabled = !selected;
  const error = file && !selected;
  setStatus(error ? "Choose a nonempty export no larger than 32 MB." : "", error);
}

picker.addEventListener("change", () => selectFile(picker.files[0]));
for (const event of ["dragenter", "dragover"]) {
  drop.addEventListener(event, e => {
    e.preventDefault();
    if (!pending) drop.classList.add("is-dragging");
  });
}
drop.addEventListener("dragleave", () => drop.classList.remove("is-dragging"));
drop.addEventListener("drop", e => {
  e.preventDefault();
  drop.classList.remove("is-dragging");
  if (pending) return;
  if (e.dataTransfer.files.length !== 1) {
    setStatus("Drop one export at a time.", true);
    return;
  }
  selectFile(e.dataTransfer.files[0]);
});

function showResult(metadata, zip) {
  const { manifest, warnings, filename } = metadata;
  $("result-kind").textContent = manifest.type === "skill" ? "BEam skill" : "BEam theme";
  $("result-title").textContent = `${manifest.name} v${manifest.version}`;
  zipURL = URL.createObjectURL(new Blob([zip], { type: "application/zip" }));
  download.href = zipURL;
  download.download = filename;
  $("warning-list").replaceChildren(...warnings.map(warning => {
    const item = document.createElement("li");
    item.textContent = warning;
    return item;
  }));
  $("warning-summary").textContent = `${warnings.length} conversion ${warnings.length === 1 ? "note" : "notes"}`;
  $("warnings").hidden = warnings.length === 0;
  $("warnings").open = false;
  result.hidden = false;
  setStatus("Your ZIP is ready.");
}

function newWorker() {
  const workerURL = new URL("worker.js", import.meta.url);
  workerURL.search = new URL(import.meta.url).search;
  const instance = new Worker(workerURL);
  instance.onmessage = ({ data }) => {
    if (data.type === "working") {
      setStatus("Converting locally…");
      return;
    }
    setPending(false);
    if (data.type === "ready") showResult(data.metadata, data.zip);
    else setStatus(data.message, true);
  };
  instance.onerror = () => {
    instance.terminate();
    worker = undefined;
    setPending(false);
    setStatus("The browser converter stopped. Try again or use the CLI download.", true);
  };
  return instance;
}

async function readOptional(id, limit) {
  const file = $(id).files[0];
  if (!file) return null;
  if (file.size > limit) throw new Error(`${file.name} exceeds the allowed upload size.`);
  return file.arrayBuffer();
}

form.addEventListener("submit", async e => {
  e.preventDefault();
  if (!selected || pending) return;
  clearResult();
  setPending(true);
  setStatus(worker ? "Reading the export…" : "Loading the browser converter. The first run may take a moment.");
  try {
    const [input, icon, menuMap] = await Promise.all([
      selected.arrayBuffer(), readOptional("icon", 16 * 1024 * 1024), readOptional("map", 1024 * 1024)
    ]);
    const options = {
      name: $("name").value.trim() || null,
      package_name: $("package-name").value.trim() || null,
      entry: $("entry").value.trim() || null,
      phrase: $("phrases").value.split(",").map(text => text.trim()).filter(Boolean),
      icon_size: $("icon-size").value === "" ? null : $("icon-size").valueAsNumber,
      strict: $("strict").checked
    };
    worker ||= newWorker();
    worker.postMessage({ input, icon, menuMap, options }, [input, icon, menuMap].filter(Boolean));
  } catch (error) {
    setPending(false);
    setStatus(error.message, true);
  }
});
