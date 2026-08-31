from lxml import etree
import glob

def taux(c, m):
    total = c + m
    return round(100 * c / total, 2) if total else 0.0

xml_files = sorted(glob.glob("jacoco-*.xml"))

modules = {}
for filepath in xml_files:
    module = filepath.replace("jacoco-", "").replace(".xml", "")
    tree = etree.parse(filepath)
    root = tree.getroot()
    modules[module] = {}
    for package in root.findall("package"):
        name = package.get("name").replace("/", ".")
        has_line_counter = any(c.get("type") == "LINE" for c in package.findall("counter"))
        if not has_line_counter:
            continue
        lc = lm = bc = bm = 0
        for clas in package.findall("class"):
            for method in clas.findall("method"):
                line = method.find("counter[@type='LINE']")
                branch = method.find("counter[@type='BRANCH']")
                if line is not None:
                    lc += int(line.get("covered"))
                    lm += int(line.get("missed"))
                if branch is not None:
                    bc += int(branch.get("covered"))
                    bm += int(branch.get("missed"))
        if lc + lm + bc + bm > 0:
            modules[module][name] = (lc, lm, bc, bm)

for module, packages in sorted(modules.items()):
    print(f"\n=== {module} ===")
    for name, (lc, lm, bc, bm) in sorted(packages.items()):
        print(f"  {name}: LINE={taux(lc, lm)}%  BRANCH={taux(bc, bm)}%")
