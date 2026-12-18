import sys
import json
import xml.etree.ElementTree as ET
from pathlib import Path

if len(sys.argv) < 3:
    print("Usage: python inject_mutants.py <mutations.xml> <source.java>")
    sys.exit(1)

xml_path = Path(sys.argv[1])
source_path = Path(sys.argv[2])

if not xml_path.exists():
    print(f"XML report not found: {xml_path}")
    sys.exit(1)

root = ET.parse(xml_path).getroot()
mutations = root.findall("mutation")

survived = [m for m in mutations if m.get("status") == "SURVIVED"]
killed = [m for m in mutations if m.get("status") == "KILLED"]

print(f"Total mutants: {len(mutations)}")
print(f"Killed: {len(killed)}")
print(f"Survived: {len(survived)}")

score = (len(killed) / len(mutations) * 100) if mutations else 0
print(f"Mutation score: {score:.2f}%")

survivor_data = []

for i, m in enumerate(survived, 1):
    data = {
        "id": i,
        "mutatedClass": m.findtext("mutatedClass"),
        "mutatedMethod": m.findtext("mutatedMethod"),
        "lineNumber": m.findtext("lineNumber"),
        "mutator": m.findtext("mutator"),
        "description": m.findtext("description"),
        "status": m.get("status"),
    }
    survivor_data.append(data)
    print(f"\nSurvivor {i}:")
    print(json.dumps(data, indent=2))

output_path = Path("survived_mutants.json")
output_path.write_text(json.dumps(survivor_data, indent=2), encoding="utf-8")
print(f"\nSurvivors saved to: {output_path.resolve()}")
