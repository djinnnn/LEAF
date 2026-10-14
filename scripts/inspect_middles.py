from pathlib import Path

from xml2rfc.parser import XmlRfcParser


RFC_DIR = Path(
    "/data/wuyue/Project/formalize/LEAF-RFC-Agent/corpus/rfcxml/doq"
)

TARGET_TAGS = {
    "section",
    "t",
    "ul",
    "ol",
    "dl",
    "li",
    "dt",
    "dd",
    "xref",
    "table",
}


def short_text(node, limit=120):
    text = " ".join("".join(node.itertext()).split())
    if len(text) > limit:
        return text[:limit] + "..."
    return text


def dump_node(node, depth=0):
    indent = "  " * depth

    if node.tag in TARGET_TAGS:
        print(
            f"{indent}<{node.tag}> "
            f"attrib={dict(node.attrib)} "
            f"text={short_text(node)!r}"
        )

    for child in node:
        dump_node(child, depth + 1)


def inspect_file(path: Path):
    print("\n" + "=" * 100)
    print(path.name)
    print("=" * 100)

    xmlrfc = XmlRfcParser(str(path)).parse()
    root = xmlrfc.getroot()

    middle = root.find("middle")

    if middle is None:
        print("No <middle> element found.")
        return

    dump_node(middle)


def main():
    for path in sorted(RFC_DIR.glob("*.xml")):
        inspect_file(path)


if __name__ == "__main__":
    main()