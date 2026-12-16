#!/usr/bin/env python3
"""Convert local Phoenix package exports into BEacon installable archives."""

import argparse
import hashlib
import io
import json
import math
import re
import stat
import struct
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

from PIL import Image, ImageColor, ImageDraw

ROOT = Path(__file__).resolve().parent
THEME_MAGIC = b"PHXTHM1\n"
MAX_ZIP = 32 * 1024 * 1024
MAX_EXPANDED = 64 * 1024 * 1024
MAX_ENTRIES = 1024
MAX_DECODED_IMAGES = 256 * 1024 * 1024
SEMVER = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
SKILL_NAME = re.compile(r"@be/[a-z0-9][a-z0-9-]{0,79}")
IMPORT = re.compile(r"""\brequire\s*\(\s*(['"])([^'"\n]+)\1\s*\)""")
REQUIRE = re.compile(r"\brequire\s*\(")
PHOENIX_API = re.compile(
    r"""@phoenix/|phoenix-native-context|(?:\bglobal\.be\.phoenix\w*|"""
    r"""\bcontext\.(?:attention|speech|services|launchers|hooks|appRoot|dataRoot))"""
)
FACE_ONLY = {"display", "speech", "audio"}
PERMISSION_MAP = {"microphone": "microphone", "camera": "camera"}
BUILTINS = set(
    "assert buffer child_process cluster console constants crypto dgram dns domain events fs http https "
    "module net os path process punycode querystring readline repl stream string_decoder timers tls tty "
    "url util v8 vm zlib".split()
)
TIC_ENTRY = "2301473ae61562cef3333f89a693d2f458dd7a13ec068b22be403d4854b48923"
TIC_MAIN = "009d402d0e5379350c432a4a34ce7ec72967c48e43d35b1f5be57c29177d1a6d"
THEME_PROFILES = {
    "app-a8d18f7f-7846-4ab9-9f22-380666cdd1ed": (44, 68, "x0 y11", 13, "x0 y-36", 1.10),
    "app-052e76e4-3f56-4249-be32-5e7869cd6ae0": (34, 62, "x0 y16", 15.5, "x0 y-32", 1.19),
}
PHRASE_COMMON = set((
    "a an the and or but so to of in on at for with from about into over up down out off by as if then "
    "what whats who whos whom whose where wheres when whens why how hows which "
    "is are was were be been am do does did dont doesnt didnt can cant could couldnt will wont would wouldnt shall should "
    "may might must have has had havent isnt arent "
    "i im ive id ill me my mine you youre your yours we us our he him his she her it its they them their this that these those "
    "there theres here hey hi hello ok okay jibo please thanks thank yes no not just really very much more some any all "
    "tell say ask play show set turn take open start stop go get give make let lets look find help put know think want "
    "like need see hear talk read sing dance"
).split())


class ConversionError(ValueError):
    """An input needs correction before conversion can continue."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_object(data, name):
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ConversionError(f"{name} must contain a JSON object")
    return value


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def require_version(value):
    if not isinstance(value, str) or not SEMVER.fullmatch(value):
        raise ConversionError("Missing or invalid release version")
    return value


def require_name(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 120 or any(ord(c) < 32 for c in value):
        raise ConversionError("Missing or invalid package display name")
    return value.strip()


def safe_path(name):
    if not name or name.startswith("/") or re.search(r"[\\:\x00-\x1f]", name):
        raise ConversionError(f"Unsafe archive path: {name!r}")
    if any(part in ("", ".", "..") for part in name.split("/")):
        raise ConversionError(f"Unsafe archive path: {name!r}")
    return name


def read_archive(data):
    files = {}
    seen = set()
    expanded = 0

    def add(name, size, read):
        nonlocal expanded
        name = safe_path(name)
        folded = name.casefold()
        if folded in seen:
            raise ConversionError(f"Duplicate archive path: {name}")
        seen.add(folded)
        expanded += size
        if len(seen) > MAX_ENTRIES or expanded > MAX_EXPANDED:
            raise ConversionError("Archive exceeds the entry count or expanded size limit")
        if read is not None:
            content = read()
            if len(content) != size:
                raise ConversionError(f"Incomplete archive entry: {name}")
            files[name] = content

    stream = io.BytesIO(data)
    if zipfile.is_zipfile(stream):
        with zipfile.ZipFile(stream) as archive:
            for item in archive.infolist():
                kind = stat.S_IFMT(item.external_attr >> 16)
                if kind not in (0, stat.S_IFREG, stat.S_IFDIR) or item.flag_bits & 1:
                    raise ConversionError(f"Encrypted or special archive entry: {item.filename}")
                name = item.filename.rstrip("/")
                add(name, item.file_size, None if item.is_dir() else lambda: archive.read(item))
    else:
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:*") as archive:
            for index, item in enumerate(archive):
                if index >= MAX_ENTRIES:
                    raise ConversionError("Archive exceeds the entry count limit")
                if item.name in (".", "./") and item.isdir():
                    continue
                name = item.name.removeprefix("./").rstrip("/")
                if not item.isdir() and not item.isfile():
                    raise ConversionError(f"Special archive entry: {item.name}")
                if not item.isdir() and item.issparse():
                    raise ConversionError(f"Sparse archive entry: {item.name}")
                add(name, item.size, None if item.isdir() else lambda: archive.extractfile(item).read())

    entry_names = {name.casefold() for name in files}
    for name in files:
        if any(parent.as_posix().casefold() in entry_names for parent in PurePosixPath(name).parents):
            raise ConversionError(f"Archive contains a file used as a directory: {name}")

    if "app.json" in files:
        return files
    manifests = [name for name in files if name.endswith("/app.json")
                 and "node_modules" not in name.split("/")]
    if not manifests:
        raise ConversionError("No Phoenix skill manifest (app.json) found in the archive")
    if len(manifests) != 1:
        raise ConversionError("The archive contains multiple Phoenix skill manifests. Choose an export for one skill.")
    prefix = manifests[0].removesuffix("app.json")
    return {name[len(prefix):]: raw for name, raw in files.items() if name.startswith(prefix)}


def read_png(data, label):
    with Image.open(io.BytesIO(data)) as image:
        if image.format != "PNG" or max(image.size) > 4096:
            raise ConversionError(f"{label} must be a PNG no larger than 4096×4096")
        image.verify()
    with Image.open(io.BytesIO(data)) as image:
        return image.convert("RGBA")


def png(image):
    buf = io.BytesIO()
    image.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def unpack_theme(data):
    if len(data) < 12:
        raise ConversionError("Truncated Phoenix theme header")
    length = struct.unpack_from(">I", data, 8)[0]
    end = 12 + length
    if length > 1024 * 1024 or end > len(data):
        raise ConversionError("Invalid Phoenix theme manifest length")
    metadata = json_object(data[12:end], "Phoenix theme manifest")
    if metadata.get("kind") != "theme" or metadata.get("runtime") != "phoenix-menu-theme-v1":
        raise ConversionError("Unsupported Phoenix theme runtime")
    images = {}
    descriptors = metadata.get("assets")
    if not isinstance(descriptors, list) or len(descriptors) > MAX_ENTRIES:
        raise ConversionError("Invalid Phoenix theme asset list")
    decoded = 0
    for desc in descriptors:
        if not isinstance(desc, dict):
            raise ConversionError("Invalid Phoenix theme asset descriptor")
        ident, size = desc.get("id"), desc.get("bytes")
        if not isinstance(ident, str) or ident in images or type(size) is not int or size < 1 or size > 16 * 1024 * 1024 or end + size > len(data):
            raise ConversionError("Invalid Phoenix theme asset range or repeated ID")
        payload = data[end:end + size]
        end += size
        if desc.get("mediaType") != "image/png" or digest(payload) != desc.get("sha256"):
            raise ConversionError(f"Theme asset failed type or SHA-256 verification: {ident}")
        width, height = desc.get("width"), desc.get("height")
        if any(type(value) is not int or not 1 <= value <= 4096 for value in (width, height)):
            raise ConversionError(f"Invalid theme asset dimensions: {ident}")
        decoded += width * height * 4
        if decoded > MAX_DECODED_IMAGES:
            raise ConversionError("Phoenix theme exceeds the decoded image budget")
        image = read_png(payload, ident)
        if image.size != (width, height):
            raise ConversionError(f"Theme asset size does not match its descriptor: {ident}")
        images[ident] = payload
    if end != len(data):
        raise ConversionError("Unexpected data after the last Phoenix asset")
    return metadata, images


def blend(first, second, amount):
    return tuple(round(a + (b - a) * amount) for a, b in zip(first, second))


def circle_button(palette):
    size, radius = 384, 148
    top, bottom, accent = (ImageColor.getrgb(palette[k]) for k in ("surface", "surfaceSecondary", "accent"))
    points = []
    for y in range(size):
        dy = (y + 0.5 - 150) / radius
        for x in range(size):
            dx = (x + 0.5 - size / 2) / radius
            distance = math.hypot(dx, dy) * radius
            coverage = min(1, max(0, radius + 0.5 - distance))
            if not coverage:
                points.append((0, 0, 0, 0))
                continue
            base = blend(top, bottom, min(1, (dy + 1) / 1.72))
            glow = 0.49 * math.exp(-((dx / 0.59) ** 2 + ((dy - 1.02) / 0.45) ** 2))
            edge = 0.09 * min(1, max(0, (distance - radius + 2) / 2))
            points.append((*blend(base, accent, glow + edge), round(255 * coverage)))
    image = Image.new("RGBA", (size, size))
    image.putdata(points)
    return image


def card_button(palette):
    scale = 3
    width, height = 352, 388

    def box(*bounds):
        return tuple(value * scale for value in bounds)

    canvas = Image.new("RGBA", (width * scale, height * scale))
    mask = Image.new("L", canvas.size)
    outline = box(5, 4, 346, 382)
    ImageDraw.Draw(mask).rounded_rectangle(outline, radius=47 * scale, fill=255)
    face = Image.new("RGBA", canvas.size, palette["surface"])
    draw = ImageDraw.Draw(face)
    draw.rectangle(box(0, 268, width, height), fill=palette["surfaceSecondary"])
    draw.line(box(0, 268, width, 268), fill=palette.get("divider", palette["surface"]), width=scale)
    canvas.paste(face, mask=mask)
    ImageDraw.Draw(canvas).rounded_rectangle(outline, radius=47 * scale, outline=palette.get("rim", palette["accent"]), width=2 * scale)
    return canvas.resize((width, height), Image.Resampling.LANCZOS)


def fit_icon(data, factor):
    if factor == 1:
        return data
    image = read_png(data, "icon")
    bounds = image.getbbox()
    if not bounds:
        return data
    width, height = image.size
    limits = [width / (2 * max(width / 2 - bounds[0], bounds[2] - width / 2, 1)),
              height / (2 * max(height / 2 - bounds[1], bounds[3] - height / 2, 1))]
    factor = max(1, min(factor, *limits))
    scaled = image.resize((round(width * factor), round(height * factor)), Image.Resampling.LANCZOS)
    left, top = (scaled.width - width) // 2, (scaled.height - height) // 2
    return png(scaled.crop((left, top, left + width, top + height)))


def banner_image(data, known_preview):
    source = read_png(data, "preview")
    if known_preview and source.size == (720, 720):
        source = source.crop((32, 50, 688, 419))
    source.thumbnail((960, 540), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (source.width, source.height), "#10151D")
    canvas.paste(source, mask=source.getchannel("A"))
    return png(canvas)


def theme_converted(data, opts, warnings):
    metadata, images = unpack_theme(data)
    theme = metadata["theme"]
    layout = theme.get("layout", "native")
    if layout not in ("native", "slide"):
        raise ConversionError(f"Unsupported Phoenix menu layout: {layout!r}")
    dynamic = layout == "slide"
    palette = {key: theme["palette"].get(key) for key in ("background", "surface", "surfaceSecondary", "accent")}
    if any(not isinstance(c, str) or not COLOR.fullmatch(c) for c in palette.values()):
        raise ConversionError("Theme needs valid background, surface, surfaceSecondary and accent colors")
    profile = THEME_PROFILES.get(metadata.get("appId"))
    geometry = profile or ((34, 62, "x0 y16", 15.5, "x0 y-32", 1.15) if dynamic
                           else (44, 68, "x0 y11", 13, "x0 y-36", 1.10))
    size, icons, icon_pos, text, text_pos, factor = geometry
    if opts.icon_size is not None:
        icons = opts.icon_size
        if not math.isfinite(icons) or not 0 < icons <= 1000:
            raise ConversionError("--icon-size must be above 0 and at most 1000")
    if profile and dynamic:
        palette.update(divider="#204553", rim="#285363")
    config = dict(menuType="dynamic" if dynamic else "native", buttonColors=False, backgroundColor=palette["background"],
                  buttonSize=size, iconSize=icons, iconPlacement=icon_pos, textSize=text, textPlacement=text_pos)
    name = require_name(opts.name or metadata.get("name"))
    manifest = dict(name=name, version=require_version(metadata.get("version")), supported="3.1.6", type="theme")
    button = card_button(palette) if dynamic else circle_button(palette)
    files = {"manifest.json": json_bytes(manifest), "menu/menu.json": json_bytes(config), "menu/button.png": png(button)}
    item_map = json_object((opts.menu_map or ROOT / "menu-map.json").read_bytes(), "menu map")
    targets = {}
    for menu in theme.get("overrides", []):
        menu_key = menu["menuKey"]
        config_items = item_map.get(menu_key, {})
        if not isinstance(config_items, dict):
            raise ConversionError(f"Invalid menu map for {menu_key}")
        for item in menu["icons"]:
            asset, item_id = item["asset"], item["itemId"]
            if asset not in images:
                raise ConversionError(f"Theme override references a missing image: {asset}")
            filename = config_items.get(item_id)
            if filename is None:
                warnings.append(f"No BEam icon filename for {menu_key}/{item_id}")
                continue
            if not isinstance(filename, str) or "/" in filename or not re.fullmatch(r"[^.][^/]*\.png", filename):
                raise ConversionError(f"Invalid BEam icon filename: {filename!r}")
            safe_path(filename)
            path = "icons/" + filename
            old = targets.get(path.casefold())
            if old is not None and old != (path, asset):
                raise ConversionError(f"Conflicting Phoenix icons resolve to BEam filename {filename}")
            targets[path.casefold()] = (path, asset)
    for path, asset in targets.values():
        files[path] = fit_icon(images[asset], factor)
    preview = images.get(theme.get("previewAsset")) or images.get(theme.get("background", {}).get("asset"))
    if preview:
        files["banner.png"] = banner_image(preview, bool(profile))
    if theme.get("background", {}).get("asset"):
        warnings.append("BEam uses a solid menu field. The Phoenix background image is available only in the preview when shown there.")
    if theme.get("fonts"):
        warnings.append("BEam supplies its own white label font and hides themed menu titles.")
    if dynamic:
        warnings.append("BEam slides standard menus and uses shared button artwork; Phoenix focus rings and per-menu layout exceptions are unavailable.")
    description = "Phoenix menu theme for BEam with " + ("continuously scrolling cards." if dynamic else "native menu paging.")
    files["README.md"] = (f"# {name}\n\n{description}\n\n"
                          "In BEacon, open **Store → ⋯ → Upload ZIP**, then select the installed theme and choose **Apply**.\n").encode()
    return files


def launch_phrases(values, warnings):
    if not isinstance(values, list):
        raise ConversionError("Launch phrases must be a list of strings")
    accepted, seen = [], set()
    for raw in values:
        if not isinstance(raw, str):
            raise ConversionError("Launch phrases must be strings")
        phrase = re.sub(r"[^a-z0-9 ]+", " ", raw.lower().replace("'", "").replace("’", ""))
        phrase = " ".join(phrase.split())
        phrase = re.sub(r"^(?:hey )?jibo ", "", phrase)
        phrase = re.sub(r"^(?:(?:please|can you|could you|would you|will you) )+", "", phrase)
        phrase = re.sub(r" please$", "", phrase)
        if "{" in raw or "}" in raw or len(phrase) > 100 or not (set(phrase.split()) - PHRASE_COMMON):
            warnings.append(f"Skipped a launch phrase that needs a more specific plain-text alias: {raw!r}")
        elif phrase not in seen:
            if len(accepted) == 20:
                warnings.append("BEam supports at most 20 launch phrases; remaining aliases were omitted.")
                break
            seen.add(phrase)
            accepted.append(phrase)
    return accepted


def skill_permissions(app, blockers):
    required = app.get("permissions", [])
    optional = app.get("optionalPermissions", [])
    if any(not isinstance(values, list) or any(not isinstance(v, str) for v in values) for values in (required, optional)):
        raise ConversionError("Invalid Phoenix permissions metadata")
    unmapped = sorted(set(required).difference(FACE_ONLY, PERMISSION_MAP))
    if unmapped:
        blockers.append("Phoenix permissions (" + ", ".join(unmapped) + ")")
    if set(optional) - FACE_ONLY:
        blockers.append("Phoenix optional access that BEam cannot grant dynamically")
    return sorted({PERMISSION_MAP[value] for value in required if value in PERMISSION_MAP})


def selected_main(files, app, package, override, warnings):
    declared = safe_path(str(app.get("entry", "entry.js")).removeprefix("./"))
    main = safe_path(str(override or package.get("main", "index.js")).removeprefix("./"))
    if main not in files or not main.endswith(".js"):
        raise ConversionError(f"Missing JavaScript skill entry point: {main}")
    if declared not in files:
        raise ConversionError(f"Missing Phoenix entry point: {declared}")
    wrapper = files[declared].decode()
    tic = digest(files[declared]) == TIC_ENTRY and digest(files[main]) == TIC_MAIN
    if tic:
        files[main] = (ROOT / "adapter-tic-tac-toe.js").read_bytes()
        warnings.append("Applied the registered BEam screen and lifecycle adapter for Phoenix Tic-Tac-Toe.")
    elif declared != main:
        if not override:
            standard_calls = {"attention", "speech", "services", "appRoot", "hooks", "launchers", "settings"}
            context_calls = set(re.findall(r"\bcontext\.(\w+)", wrapper))
            loads_main = re.search(r"""\bsupport\.load\(\s*['"]""" + re.escape(main) + r"""['"]\s*\)""", wrapper)
            if not loads_main or not context_calls <= standard_calls:
                raise ConversionError("Manual port required for this Phoenix launcher; supply an audited BeSkill with --entry")
        warnings.append("BEam replaces the Phoenix launch wrapper. Review any wrapper-only settings, setup and lifecycle behavior.")
    source = files[main].decode()
    exported = re.search(r"\b(?:module\.exports\s*=|(?:module\.)?exports\.Skill\s*=)", source)
    if "BeSkill" not in source or not exported:
        raise ConversionError(f"Manual port required: {main} must export a CommonJS BeSkill class. "
                              "If this export includes a compatible class in another file, select it as the skill entry.")
    return declared, main, tic


def resolve_local(files, target):
    candidate = PurePosixPath(target)
    if candidate.is_absolute() or target.startswith("../") or target == ".":
        return False
    choices = (target, target + ".js", target + ".json", target + "/index.js", target + "/index.json")
    return any(name in files for name in choices) or target + "/package.json" in files


def inspect_dependencies(files):
    import posixpath

    problems = set()
    for path, raw in files.items():
        if not path.endswith(".js") or "/node_modules/" in "/" + path:
            continue
        source = raw.decode()
        if PHOENIX_API.search(source):
            problems.add(f"{path} still references the Phoenix runtime")
        if re.search(r"(?m)^\s*(?:import\s+[^(']|export\s+)|\?\.|\?\?|\basync\s+(?:function\b|\w+\s*\(|\([^)]*\)\s*=>)", source):
            problems.add(f"{path} may require compilation for Jibo's Node 6 runtime")
        imports = list(IMPORT.finditer(source))
        if len(imports) != len(REQUIRE.findall(source)):
            problems.add(f"{path} uses a dynamic or unsupported require()")
        for item in imports:
            name = item.group(2)
            if name.startswith("."):
                target = posixpath.normpath(posixpath.join(posixpath.dirname(path), name))
                available = resolve_local(files, target)
            elif name in BUILTINS or name == "jibo" or name == "@be/be-framework":
                available = True
            else:
                available = False
                for parent in [PurePosixPath(path).parent, *PurePosixPath(path).parent.parents]:
                    target = (parent / "node_modules" / name).as_posix()
                    if resolve_local(files, target):
                        available = True
                        break
            if not available:
                problems.add(f"{path} cannot resolve {name!r} from BEam or bundled files")
    if problems:
        raise ConversionError("Manual port required:\n  " + "\n  ".join(sorted(problems)))


def fallback_icon(name):
    image = Image.new("RGBA", (330, 330))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((50, 50, 280, 280), radius=43, fill="#15313F", outline="#71E4D2", width=8)
    initial = next((c.upper() for c in name if c.isascii() and c.isalnum()), "?")
    from PIL import ImageFont
    font = ImageFont.load_default(size=125)
    draw.text((165, 165), initial, font=font, fill="#F3FBFF", anchor="mm")
    return png(image)


def skill_icon(files, app, opts, name, tic, warnings):
    if opts.icon:
        source = opts.icon.read_bytes()
    elif tic:
        source = (ROOT / "adapter-tic-tac-toe.png").read_bytes()
    elif "icon.png" in files:
        source = files["icon.png"]
    elif "assets/app-icon.png" in files:
        source = files["assets/app-icon.png"]
        expected = app.get("iconImage", {})
        if expected.get("sha256") and digest(source) != expected["sha256"]:
            raise ConversionError("Phoenix app icon failed its SHA-256 check")
    else:
        warnings.append("Generated a generic launcher icon. Use --icon to provide custom PNG artwork.")
        return fallback_icon(name)
    image = read_png(source, "skill icon")
    if max(image.size) <= 330:
        return source
    image.thumbnail((330, 330), Image.Resampling.LANCZOS)
    return png(image)


def skill_converted(data, opts, warnings):
    files = read_archive(data)
    app = json_object(files["app.json"], "app.json")
    original = (json_object(files["package.json"], "package.json") if "package.json" in files
                else {"main": app.get("entry", "entry.js")})
    blockers = []
    if any(app.get(key) for key in ("storageKeys", "files", "directories")):
        blockers.append("Phoenix-managed storage, file mappings or cache directories")
    permissions = skill_permissions(app, blockers)
    if blockers:
        raise ConversionError("Manual port required for " + " and ".join(blockers))
    declared, main, tic = selected_main(files, app, original, opts.entry, warnings)
    aliases = app.get("launchNames", [])
    if not isinstance(aliases, list) or any(not isinstance(alias, str) for alias in aliases):
        raise ConversionError("Invalid Phoenix launchNames metadata")
    display_alias = next((alias.strip() for alias in aliases if alias.strip()), "")
    original_name = original.get("name")
    if original_name is None:
        source_name = app.get("name") or display_alias or app.get("appId") or ""
        original_name = re.sub(r"[^a-z0-9]+", "-", require_name(source_name).lower()).strip("-")
    elif not isinstance(original_name, str) or not original_name.strip():
        raise ConversionError("Invalid source skill package name")
    suffix = original_name.split("/")[-1]
    package_name = opts.package_name or ("@be/phoenix-" + suffix.removeprefix("phoenix-"))
    if not SKILL_NAME.fullmatch(package_name) or package_name == "@be/be":
        raise ConversionError("Invalid package name. Use --package-name @be/example")
    derived = re.sub(r"[-_]+", " ", suffix.removeprefix("phoenix-")).title()
    name = require_name(opts.name or ("Tic-Tac-Toe" if tic else app.get("name") or derived))
    version = require_version(app.get("version"))
    if original.get("version") and original["version"] != version:
        warnings.append(f"Used the Phoenix release version {version} instead of package.json version {original['version']}.")
    icon = skill_icon(files, app, opts, name, tic, warnings)

    omit = {"app.json", "package.json", "manifest.json", "support.js", "icon.png"}
    if declared != main:
        omit.add(declared)
    output = {path: raw for path, raw in files.items() if path not in omit}
    inspect_dependencies(output)
    if any(re.fullmatch(r"[^/]+/package\.json", name) for name in output):
        raise ConversionError("BEacon would see a second skill entry point in an immediate subdirectory")
    phrases = launch_phrases(aliases + opts.phrase, warnings)
    manifest = dict(name=name, version=version, supported="3.2.0", type="skill", themes=False)
    if permissions:
        manifest["permissions"] = permissions
    if phrases:
        manifest["phrases"] = phrases
    if tic:
        manifest["buttonColor"] = "#22546A #10222C"

    skill_html = "index.html"
    if skill_html not in output:
        output[skill_html] = b'<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><title>BEam skill</title></head><body></body></html>\n'
    package = {
        "name": package_name, "version": version, "main": main, "private": True,
        "config": {"standalone": True},
        "jibo": {"type": "asset-pack", "main": skill_html, "display-name": suffix, "prompt": name},
    }
    output.update({"manifest.json": json_bytes(manifest), "package.json": json_bytes(package), "icon.png": icon})
    if "README.md" not in output:
        output["README.md"] = (
            f"# {name} for BEam\n\nConverted from a Phoenix skill. Requires jibo-tbd 3.2.0 or newer.\n\n"
            "In BEacon, choose **Store → ⋯ → Upload ZIP**. Open the skill from Jibo’s main menu.\n\n"
            + ("Requested BEacon permissions: " + ", ".join(permissions) + ".\n" if permissions else "Requests no additional BEacon permissions.\n")
        ).encode()
    return output


def zip_bytes(files):
    if len(files) > MAX_ENTRIES or sum(map(len, files.values())) > MAX_EXPANDED:
        raise ConversionError("Converted package exceeds the BEacon archive limit")
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9, allowZip64=False) as archive:
        for name, raw in sorted(files.items()):
            entry = zipfile.ZipInfo(safe_path(name), date_time=(1980, 1, 1, 0, 0, 0))
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, raw, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    data = target.getvalue()
    if len(data) > MAX_ZIP:
        raise ConversionError("Converted ZIP exceeds BEacon's 32 MB compressed limit")
    return data


def default_output(source, manifest):
    name = re.sub(r"[^A-Za-z0-9]+", "-", manifest["name"]).strip("-") or "Phoenix"
    return source.with_name(f"{name}-BEam-{manifest['version']}.zip")


def convert_bundle(data, opts):
    warnings = []
    if len(data) > MAX_ZIP:
        raise ConversionError("Input exceeds the 32 MB archive limit")
    if data.startswith(THEME_MAGIC):
        if opts.entry or opts.package_name or opts.icon or opts.phrase:
            raise ConversionError("--entry, --package-name, --icon and --phrase apply to skills")
        files = theme_converted(data, opts, warnings)
    else:
        if opts.menu_map or opts.icon_size is not None:
            raise ConversionError("--menu-map and --icon-size apply to themes")
        files = skill_converted(data, opts, warnings)
    if opts.strict and warnings:
        raise ConversionError("Compatibility warnings treated as errors:\n  " + "\n  ".join(warnings))
    return zip_bytes(files), json_object(files["manifest.json"], "manifest.json"), warnings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="local Phoenix theme or skill archive")
    parser.add_argument("-o", "--output", type=Path, help="destination ZIP, which must not exist")
    parser.add_argument("--name", help="override the Store display name")
    parser.add_argument("--menu-map", type=Path, help="replacement theme menu ID to BEam icon filename JSON map")
    parser.add_argument("--icon-size", type=float, help="theme icon size as a percentage of button height")
    parser.add_argument("--entry", help="manually select a reviewed CommonJS BeSkill file in a skill package")
    parser.add_argument("--package-name", help="override the skill's @be/package-name")
    parser.add_argument("--icon", type=Path, help="override the skill launcher PNG")
    parser.add_argument("--phrase", action="append", default=[], help="add a specific voice-launch phrase")
    parser.add_argument("--strict", action="store_true", help="fail if the converter reports any compatibility warnings")
    opts = parser.parse_args()
    try:
        with opts.input.open("rb") as stream:
            data = stream.read(MAX_ZIP + 1)
        payload, manifest, warnings = convert_bundle(data, opts)
        destination = opts.output or default_output(opts.input, manifest)
        if destination.suffix.lower() != ".zip":
            raise ConversionError("The output filename must end in .zip")
        with destination.open("xb") as stream:
            stream.write(payload)
        print(f"{manifest['type'].capitalize()}: {manifest['name']} {manifest['version']} → {destination}")
        for warning in warnings:
            print(f"Note: {warning}", file=sys.stderr)
        return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError, EOFError, tarfile.TarError, zipfile.BadZipFile, Image.DecompressionBombError) as error:
        print(f"Conversion stopped: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
