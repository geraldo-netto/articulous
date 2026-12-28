"""Serialize captured SaxonC inputs and partition parameters for the native command."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Optional

import lxml.etree as etree

from ..filesystem import open_regular_file
from ..native_workspace import native_workspace
from ..xml_sources import reject_entity_references, safe_xml_parser


# Linux admits at least 128 KiB of arguments plus environment; parameters use at most a quarter.
_SAXON_ARGUMENT_BYTES = 32 * 1024
_ARGUMENT_OVERHEAD = 9  # terminating NUL and argv pointer


def _write_saxon_input(target, xml_input, base_uri):
    if isinstance(xml_input, bytes):
        if base_uri is None:
            target.write(xml_input)
            return
        root = etree.fromstring(xml_input, parser=safe_xml_parser(), base_url=base_uri)
    else:
        with open_regular_file(xml_input.resolve()) as source:
            uri = base_uri or xml_input.absolute().as_uri()
            root = etree.parse(source, parser=safe_xml_parser(), base_url=uri).getroot()
    reject_entity_references(root)
    root.set("{http://www.w3.org/XML/1998/namespace}base", root.base)
    root.getroottree().write(target, doctype="")


def _expanded_name(node, name: str) -> Optional[str]:
    if name.startswith("Q{"):
        namespace, _, local = name[2:].partition("}")
        return f"{{{namespace.strip()}}}{local}" if namespace.strip() else local
    prefix, separator, local = name.partition(":")
    if not separator:
        return name
    namespace = "http://www.w3.org/XML/1998/namespace" if prefix == "xml" else node.nsmap.get(prefix)
    return None if namespace is None else f"{{{namespace}}}{local}"


def _parameter_declarations(root):
    declarations = {}
    for node in root.iterchildren("{http://www.w3.org/1999/XSL/Transform}param"):
        expanded = _expanded_name(node, node.get("name", "").strip())
        declarations.setdefault(expanded, []).append(node)
    return declarations


def _materialize_parameter(root, name: str, nodes, value: str) -> None:
    if not nodes:
        nodes = [etree.Element("{http://www.w3.org/1999/XSL/Transform}param", name=name)]
        root.insert(0, nodes[0])
    for node in nodes:
        for child in node:
            node.remove(child)
        node.text = None
        node.attrib.pop("required", None)
        node.set("select", "'" + value.replace("'", "''") + "'")


def _saxon_parameter_name(root, name: str) -> str:
    expanded = _expanded_name(root, name)
    if expanded is None:
        raise ValueError(f"Undeclared transform parameter namespace prefix: {name.partition(':')[0]}")
    return expanded


def _expanded_parameters(root, parameters):
    names = {}
    for name in parameters or {}:
        expanded = _saxon_parameter_name(root, name)
        if expanded in names:
            raise ValueError(f"Transform parameters {names[expanded]!r} and {name!r} name the same parameter")
        names[expanded] = name
    return names


def _argument_cost(name: str, value: str) -> int:
    return len(f"{name}={value}".encode("utf-8")) + _ARGUMENT_OVERHEAD


def _saxon_parameters(root, parameters) -> dict[str, str]:
    command_parameters = {}
    declarations = None
    remaining = _SAXON_ARGUMENT_BYTES
    entries = [(_argument_cost(expanded, parameters[name]), expanded, name)
               for expanded, name in _expanded_parameters(root, parameters).items()]
    # Embedding turns untyped arguments into strings, so short, possibly typed values get the budget first.
    for cost, expanded, name in sorted(entries):
        value = parameters[name]
        if "=" not in expanded and cost <= remaining:
            command_parameters[expanded] = value
            remaining -= cost
        else:
            if declarations is None:
                declarations = _parameter_declarations(root)
            _materialize_parameter(root, name, declarations.get(expanded), value)
    return command_parameters


@contextmanager
def saxon_inputs(snapshot, xml_input, xml_base_uri, parameters):
    root = etree.fromstring(
        snapshot.documents[0][1], parser=safe_xml_parser(), base_url=snapshot.root_uri,
    )
    root.set("{http://www.w3.org/XML/1998/namespace}base", root.base)
    parameters = _saxon_parameters(root, parameters)
    with native_workspace() as workspace:
        with workspace.named_file("w+b", suffix=".xsl") as stylesheet:
            stylesheet.write(etree.tostring(root))
            captured_xsl = Path(stylesheet.name)
        with workspace.named_file("w+b", suffix=".xml") as f:
            _write_saxon_input(f, xml_input, xml_base_uri)
            xml_input = Path(f.name)
        yield xml_input, captured_xsl, parameters
