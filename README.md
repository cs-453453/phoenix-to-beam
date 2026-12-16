# Phoenix to BEam

A converter for Phoenix exports. It recognizes Phoenix menu themes by their binary header, even if the export is named `.zip` or `.tar.gz`. It also recognizes ZIP and tar skill exports with a Phoenix `app.json` at the root or inside an enclosing folder. A source `package.json` is optional.

## Use it online

Open the [GitHub Pages converter](https://cs-453453.github.io/phoenix-to-beam/), choose a Phoenix export, and download the resulting BEam ZIP. The conversion runs in a browser worker with Pyodide and Pillow. The page downloads the runtime from jsDelivr. Input files and generated ZIPs stay in the browser.

The same source backs the web app and the command-line converter. To preview the web app locally, run `python3 -m http.server 8000` from this folder and open `http://localhost:8000`.

## Run the CLI

Use Python 3.10 or newer. Keep the extracted CLI files together. The CLI can also run from this repository with the bundled menu map and adapter files.

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt

python3 phoenix_to_beam.py Ember.phtheme -o Ember-BEam.zip
python3 phoenix_to_beam.py Orbit.zip -o Orbit-BEam.zip
python3 phoenix_to_beam.py app-phoenix-tic-tac-toe-1.0.0.tar.gz \
  --phrase "play tic tac toe" -o Tic-Tac-Toe-BEam.zip
```

In BEacon, open **Store → ⋯ → Upload ZIP**. Themes need **Apply** after upload. Skills launch from Jibo's main menu. The converter checks packages locally and creates files only. Test each package on an actual Jibo before distribution.

## Theme conversion

The converter translates Phoenix's native and sliding layouts to BEam's native and dynamic menus. It builds button artwork from the source palette, resizes icons while preserving alpha, and matches Phoenix menu item IDs to BEam icon filenames. It uses the device-tested sizing profiles for Ember and Orbit. Other themes use layout-specific defaults. Unmatched icons are reported on stderr.

BEam supplies its menu typography and solid background, and uses shared button artwork. Theme output includes a Store banner when the Phoenix bundle has a preview or background. Themes target jibo-tbd 3.1.6 or newer.

- Use `--icon-size 66` to override the icon size as a percentage of button height.
- Use `--menu-map my-map.json` to replace the bundled ID-to-filename mappings. Each top-level key is a Phoenix menu key. Each value maps Phoenix item IDs to BEam PNG filenames. BEam matches filenames globally, so two different icons cannot override the same filename.

## Skill conversion

Automatic conversion supports self-contained CommonJS skills that export a BEam-compatible `BeSkill` class directly, or through a conventional Phoenix launcher that loads that class. The converter builds the BEam package and Store manifests, normalizes voice launch phrases, and carries over supported art and bundled files. It applies an adapter to the exact recognized Phoenix Tic-Tac-Toe launcher and main script. Skills target jibo-tbd 3.2.0 or newer.

For a skill with a different launcher, `--entry path/to/index.js` selects a reviewed, already-compatible class inside the archive. `--name`, `--package-name @be/example`, `--icon icon.png`, and repeated `--phrase` options customize the listing. The converter can generate a basic icon when artwork is absent.

Skills using custom Phoenix setup, hooks, managed storage, unsupported grants, or dependencies outside the archive may need a manual port. The converter stops when it detects those incompatibilities. It reports unresolved imports and common syntax that needs compiling for Jibo's Node 6. Those checks are heuristic. Conversion does not run the supplied JavaScript or install anything on Jibo. Review third-party skill code before installing it.

Run `python3 phoenix_to_beam.py --help` for all options. Use `--strict` to reject any conversion that reports warnings. The output path must be new so a conversion cannot overwrite a release ZIP.
