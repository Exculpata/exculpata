"""OOXML provenance without field execution, relationship fetches or body conflation."""
from __future__ import annotations

from itertools import groupby
from operator import itemgetter
import re

from .archive_parts import safe_name
from .discovery_formats import DOCX_MEDIA_TYPE, PPTX_MEDIA_TYPE

_BASE = "http://schemas.openxmlformats.org/"
WORD_NS = _BASE + "wordprocessingml/2006/main"
_W = "{" + WORD_NS + "}"
_P = "{" + _BASE + "presentationml/2006/main}"
_A = "{" + _BASE + "drawingml/2006/main}"
SPREADSHEET_NS = _BASE + "spreadsheetml/2006/main"
OFFICE_REL_NS = _BASE + "officeDocument/2006/relationships"
PACKAGE_REL_NS = _BASE + "package/2006/relationships"
CONTENT_TYPES_NS = _BASE + "package/2006/content-types"
_TYPES = "{" + CONTENT_TYPES_NS + "}"
_CHANGES = {_W + name: layer for name, layer in (
    ("ins", "insertion"), ("del", "deletion"), ("moveTo", "insertion"), ("moveFrom", "deletion"),
    ("comment", "comment"), ("footnote", "footnote"), ("endnote", "endnote"),
    ("delText", "deletion"), ("instrText", "field"), ("delInstrText", "field"),
)}
_CONTROL = {_W + "tab": "\t", _W + "br": "\n", _W + "cr": "\n"}
_TEXT = frozenset(_W + name for name in ("t", "delText", "instrText", "delInstrText"))
_OFF = {"off", "false", "0"}


def _concealed(props):
    if props is None:
        return False
    return any(item.tag in {_W + "vanish", _W + "specVanish", _W + "webHidden"}
               and item.get(_W + "val", "true").casefold() not in _OFF for item in props)


def hidden_styles(package):
    """Resolve the conservative union of inherited hiding properties."""
    if "word/styles.xml" not in package.members:
        return frozenset()
    styles = package.xml("word/styles.xml")
    parents, defaults, hidden = {}, set(), set()
    if _concealed(styles.find(f"{_W}docDefaults/{_W}rPrDefault/{_W}rPr")):
        hidden.add("")
    for node in styles.findall(_W + "style"):
        key = node.get(_W + "styleId")
        if not key or key in parents:
            raise ValueError("Ambiguous style")
        base = node.find(_W + "basedOn")
        parents[key] = base.get(_W + "val") if base is not None else None
        if _concealed(node.find(_W + "rPr")):
            hidden.add(key)
        if node.get(_W + "default", "0").lower() not in _OFF:
            defaults.add(key)
    resolved = set()
    for key in parents:
        trail = set()
        while key in parents and key not in resolved:
            if key in trail or len(trail) >= 96:
                raise ValueError("Invalid style inheritance")
            trail.add(key)
            if key in hidden:
                break
            key = parents[key]
        if key in hidden:
            hidden.update(trail)
        resolved.update(trail)
    if defaults & hidden:
        hidden.add("")
    return frozenset(hidden)


def word_runs(node, hidden=frozenset(), state=("body", "", "", "")):
    """Yield each piece once, retaining the innermost recorded change identity."""
    layer, author, timestamp, identity = state
    tag = node.tag
    if tag in _CHANGES:
        if layer != "hidden":
            layer = _CHANGES[tag]
        author = node.get(_W + "author", author)
        timestamp = node.get(_W + "date", timestamp)
        identity = node.get(_W + "id", identity)
    elif tag.endswith("}AlternateContent"):
        layer = "alternate"
    if tag in {_W + "p", _W + "r", _W + "tbl"}:
        props = node.find(tag + "Pr")
        style = props.find(tag + "Style") if props is not None else None
        if (_concealed(props) or "" in hidden
                or style is not None and style.get(_W + "val") in hidden):
            layer = "hidden"
    if tag in _TEXT or tag in _CONTROL:
        yield (layer, author, timestamp, identity), _CONTROL.get(tag, node.text or "")
        return
    for child in node:
        yield from word_runs(child, hidden, (layer, author, timestamp, identity))
    if tag == _W + "p":
        yield (layer, author, timestamp, identity), "\n"


def visible_text(node, hidden=frozenset()):
    return "".join(text for key, text in word_runs(node, hidden) if key[0] == "body").strip()


def _word_layers(package, document, hidden):
    for name in package.members:
        if name == "word/document.xml":
            node, kind = document.find(_W + "body"), "body"
        elif name in {"word/comments.xml", "word/footnotes.xml", "word/endnotes.xml"}:
            node, kind = package.xml(name), name[5:-5]
        elif re.fullmatch(r"word/(header|footer)[0-9]+\.xml", name):
            node, kind = package.xml(name), "margin"
        else:
            continue
        if node is None:
            raise ValueError("No document body")
        runs = word_runs(node, hidden, (kind, "", "", ""))
        for ordinal, (key, chunks) in enumerate(groupby(runs, itemgetter(0)), 1):
            layer, author, timestamp, identity = key
            text = "".join(chunk for _, chunk in chunks).strip()
            if text:
                yield dict(layer=layer, part=name, locator=f"{name} · segment {ordinal}",
                           text=text, author=author, timestamp=timestamp, change_id=identity)


def _slide_order(package, presentation, gaps):
    names = {name for name in package.members if re.fullmatch(r"ppt/slides/slide[1-9][0-9]{0,8}\.xml", name)}
    listing = presentation.find(_P + "sldIdLst")
    if listing is None:
        gaps.append("slide_list_missing_using_numbered_parts")
        return sorted(names, key=lambda name: int(name[16:-4])), []
    relations = {}
    for rel in package.xml("ppt/_rels/presentation.xml.rels"):
        if rel.get("TargetMode", "Internal") != "Internal" or rel.get("Type") != OFFICE_REL_NS + "/slide":
            continue
        target = rel.get("Target", "")
        member = target[1:] if target.startswith("/") else "ppt/" + target
        key = rel.get("Id")
        if not key or key in relations or not safe_name(member) or member not in names:
            raise ValueError("Ambiguous slide relationship")
        relations[key] = member
    order = [relations.get(item.get(f"{{{OFFICE_REL_NS}}}id")) for item in listing.findall(_P + "sldId")]
    if None in order or len(order) != len(set(order)):
        raise ValueError("Ambiguous slide membership")
    omitted = names.difference(order)
    if omitted:
        gaps.append("unlisted_slide_parts")
    return order, sorted(omitted)


def _drawing(node, layer):
    if node.tag in {_P + "sp", _P + "grpSp", _P + "graphicFrame", _P + "cxnSp"}:
        props = node.find(f"./*/{_P}cNvPr")
        if props is not None and props.get("hidden", "0").casefold() not in _OFF:
            layer = "hidden_shape"
    if node.tag.endswith("}AlternateContent"):
        layer = "alternate"
    if node.tag in {_A + "t", _P + "text"} and node.text:
        yield layer, node.text
    for child in node:
        yield from _drawing(child, layer)
    if node.tag in {_A + "p", _A + "br", _P + "cm"}:
        yield layer, "\n"


def _slide_layers(package, presentation, gaps):
    order, omitted = _slide_order(package, presentation, gaps)
    parts = [(name, "body", n) for n, name in enumerate(order, 1)]
    parts.extend((name, "unlisted_slide", None) for name in omitted)
    for name in package.members:
        if re.fullmatch(r"ppt/notesSlides/notesSlide[0-9]+\.xml", name):
            parts.append((name, "notes", None))
        if re.fullmatch(r"ppt/comments/comment[0-9]+\.xml", name):
            parts.append((name, "comment", None))
    for name, kind, index in parts:
        root = package.xml(name)
        if index is not None:
            if root.tag != _P + "sld":
                raise ValueError("Invalid slide")
            if root.get("show", "1").lower() in _OFF:
                kind = "hidden_slide"
            elif root.get("show", "1").lower() not in ("1", "true", "on"):
                kind = "uncertain_slide"
                gaps.append(f"invalid_slide_visibility {name}")
        visible = False
        for ordinal, (layer, chunks) in enumerate(groupby(_drawing(root, kind), itemgetter(0)), 1):
            text = "".join(chunk for _, chunk in chunks).strip()
            if text:
                visible |= layer == "body"
                yield dict(layer=layer, part=name, slide=index, text=text, locator=f"{name} · segment {ordinal}")
        if kind == "body" and not visible:
            gaps.append(f"no_native_slide_text {name}")


def office_document(package, suffix):
    word = suffix == ".docx"
    name = "word/document.xml" if word else "ppt/presentation.xml"
    kind = DOCX_MEDIA_TYPE if word else PPTX_MEDIA_TYPE
    types = package.xml("[Content_Types].xml")
    content = [item.get("ContentType") for item in types.findall(_TYPES + "Override")
               if item.get("PartName") == "/" + name]
    if content != [kind + ".main+xml"]:
        raise ValueError("Office content type mismatch")
    root = package.xml(name)
    if root.tag != (_W + "document" if word else _P + "presentation"):
        raise ValueError("Invalid Office root")
    return root


def inspect_layers(package, suffix, document):
    gaps = []
    if suffix == ".docx":
        parts = _word_layers(package, document, hidden_styles(package))
    else:
        parts = _slide_layers(package, document, gaps)
    layers = []
    size = 0

    def record(item):
        nonlocal size
        size += sum(len(value) for value in item.values() if isinstance(value, str))
        if len(layers) >= 25_000 or size > 5_000_000:
            raise OverflowError("text_limit")
        if item["layer"] == "alternate":
            gaps.append("alternate_markup_requires_visual_review")
        layers.append(item)

    for item in parts:
        record(item)
    for name in package.members:
        if name in ("docProps/custom.xml", "docProps/core.xml", "docProps/app.xml"):
            for number, prop in enumerate(package.xml(name), 1):
                value = " ".join(prop.itertext()).strip()
                if value:
                    record(dict(layer="metadata", text=value, part=name, locator=f"{name} · property {number}",
                                property=prop.get("name", prop.tag.split("}")[-1])))
        elif name.endswith(".rels"):
            if any(rel.get("TargetMode", "Internal") != "Internal" for rel in package.xml(name)):
                gaps.append(f"external_relationship_ignored {name}")
        elif "/embeddings/" in name or "/media/" in name:
            gaps.append(f"embedded_content_not_rendered {name}")
    return layers, list(dict.fromkeys(gaps))
