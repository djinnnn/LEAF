# 观察 xml2rfc 实际解析出来什么
from pathlib import Path
from xml2rfc.parser import XmlRfcParser

RFC_DIR = Path(
    "/data/wuyue/Project/formalize/LEAF-RFC-Agent/corpus/rfcxml"
)

for path in sorted(RFC_DIR.glob("*.xml")):
    print("\n" + "=" * 100)
    print(path.name)
    print("=" * 100)

    parser = XmlRfcParser(str(path))
    xmlrfc = parser.parse()

    print("xmlrfc type:", type(xmlrfc))
    print("xmlrfc attrs:")
    print(dir(xmlrfc))

    tree = xmlrfc.tree
    root = tree.getroot()

    print("\nroot:")
    print("tag:", root.tag)
    print("attrib:", dict(root.attrib))

    print("\nTop-level children:")
    for child in root:
        print(" ", child.tag, dict(child.attrib))

        tags = [
        "section",
        "t",
        "ul",
        "ol",
        "dl",
        "li",
        "dt",
        "dd",
        "xref",
        "relref",
        "table",
    ]

    print("\nNode statistics:")
    for tag in tags:
        nodes = root.xpath(f".//{tag}")
        print(f"{tag:10s}: {len(nodes)}")

        for node in nodes[:2]:
            text = " ".join("".join(node.itertext()).split())
            print("   attrib =", dict(node.attrib))
            print("   text   =", repr(text[:200]))