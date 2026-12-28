"""Native safe-XML adapter; readers close before returning the owned source view."""
from functools import partial
import lxml.etree as etree
from .filesystem import open_regular_file
from .xml_contracts import XmlSource
from .xml_fields import scalar_text


def safe_xml_parser() -> etree.XMLParser:
    """
    Parser settings for in-process article and stylesheet XML reads.

    Disables external entity resolution, network access, and DTD loading
    so untrusted article XML cannot exfiltrate files or hit internal
    endpoints (SonarQube python:S2755).
    """
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
    )


def reject_entity_references(root):
    if root.getroottree().docinfo.doctype and next(root.iter(etree.Entity), None) is not None:
        raise ValueError("Unsupported XML entity reference")


def read_source(path):
    with open_regular_file(path) as stream:
        content = stream.read()
    base_uri = path.resolve().as_uri()
    root = etree.fromstring(content, parser=safe_xml_parser(), base_url=base_uri)
    reject_entity_references(root)
    serialize = partial(etree.tostring, root.getroottree(), encoding='utf-8', xml_declaration=True)
    return XmlSource(content, base_uri, root, serialize, scalar_text)
